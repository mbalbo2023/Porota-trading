"""Compare visible measures with an immutable read-only cut. Discard HTML and every raw label."""
from collections import Counter
from decimal import Decimal
import hashlib
import re

HOME_LABELS={"cash":"Caja disponible · ARS","equity":"Patrimonio PAPER · ARS","exposure":"Exposición · ARS"}
PREFIX="PnL de cierres PAPER hoy · ARS · "


def money(x,suffix=" ARS"):
    v=Decimal(str(x))
    assert v.is_finite()
    return format(v,",.2f").translate(str.maketrans(",.",".,"))+suffix


def home(cards,ref):
    assert ref["entry_authority"] is False
    labels={k:[v for title,v,_ in cards if title==name] for k,name in HOME_LABELS.items()}
    results={k:v==[money(ref["balances"][k])] for k,v in labels.items()}
    results["open"]=[v for t,v,_ in cards if t=="Operaciones abiertas"]==[money(ref["open"],"")]
    actual=Counter()
    for title,value,subtitle in cards:
        if not title.startswith(PREFIX):
            continue
        key=hashlib.sha256(title.removeprefix(PREFIX).encode()).hexdigest()
        match=re.fullmatch(r"Cerradas: ([0-9]+) · Costos: ([0-9]+(?:[.][0-9]+)?(?:[eE][+-]?[0-9]+)?)",subtitle)
        if not match:
            actual["INVALID"]+=1
        else:
            actual[key,int(match[1]),value,Decimal(match[2])]+=1
    expected=Counter((r["strategy"],r["n"],money(r["net"]),Decimal(r["fees"])) for r in ref["results"])
    results["all_closed_groups"]=actual==expected and bool(expected)
    return dict(matched=all(results.values()),checks=results,groups_read=sum(actual.values()),groups_expected=sum(expected.values()))


def funds(state,ref,paid):
    assert ref["entry_authority"] is False
    items=state["items"]
    checks=dict(totals=state["counts"]==ref["totals"],visible_keys=[[x,y] for x,y,_ in items]==ref["funds"])
    settled=[(k,fields) for k,st,fields in items if st=="REDEEMED"]
    for i,(name,info) in enumerate(sorted(paid.items()),start=1):
        matches=[fields for k,fields in settled if k==name]
        # The visible page is sorted by most recent update and then lifecycle ID.
        row=matches[0] if matches else {}
        checks[f"credit_{i}"]=row.get("Efectivo acreditado")==money(info["gross_credit"])
        checks[f"result_{i}"]=row.get("Resultado realizado")==money(info["pnl_lifetime"])
    return dict(matched=all(checks.values()),checks=checks,visible=len(items),credits_checked=len(paid))


def full_ledger(items,book):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    def art(t):
        a=datetime.fromisoformat(t)
        assert a.tzinfo is not None
        return a.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).strftime("%d/%m/%Y %H:%M:%S ART")
    if len(items)!=len(book):
        return False
    for (symbol,state,fields),record in zip(items,book,strict=True):
        if (symbol,state)!=(record["symbol"],record["state"]):
            return False
        if fields.get("Suscripción")!=art(record["opened"]) or fields.get("Importe aplicado al ciclo")!=money(record["principal"]):
            return False
        if state=="REDEEMED":
            if (fields.get("Efectivo acreditado")!=money(record["credit"]) or
                fields.get("Resultado realizado")!=money(record["realized"]) or
                fields.get("Acreditación")!=art(record["credited"])):
                return False
        elif any(k in fields for k in ("Acreditación","Efectivo acreditado","Resultado realizado")):
            return False
    return True


def follow_redemptions(root,page,ref):
    from urllib.parse import urlsplit,parse_qs
    book=[r for r in ref["book"] if r["state"]=="REDEEMED"]
    extra=book[10:]
    if not extra:
        return dict(matched=True,opened=0)
    next_page=root.get_by_role("link",name="Siguientes · rescates acreditados",exact=True)
    assert next_page.count()==1 and next_page.is_visible()
    href=next_page.get_attribute("href")
    target=urlsplit(href)
    query=parse_qs(target.query)
    assert not target.netloc and not target.scheme and target.path=="/trading/tesoreria"
    assert query.get("fci_rescates")==["10"] and query.get("fci_activos",["0"])==["0"]
    assert set(query)<={"fci_rescates","fci_activos"} and target.fragment=="fondos"
    next_page.click(timeout=4000)
    page.wait_for_url(lambda url:urlsplit(str(url)).path==target.path and parse_qs(urlsplit(str(url)).query)==query,
                      wait_until="domcontentloaded",timeout=7500)
    items=root.locator('details[data-fund-movement="REDEEMED"]')
    assert items.count()==len(extra)
    for i in range(len(extra)):
        detail=items.nth(i)
        button=detail.locator("summary").first
        if not detail.evaluate("el=>el.open"):
            button.click(timeout=2200)
        assert detail.evaluate("el=>el.open") and detail.locator("dl").is_visible()
        button.click(timeout=1800)
    observed=items.evaluate_all("""rows => rows.map(item=>[item.dataset.fundInstrument,item.dataset.fundMovement,
        Object.fromEntries(Array.from(item.querySelectorAll('dt')).map(d=>[d.textContent.trim(),d.nextElementSibling.textContent.trim()]))])""")
    return dict(matched=full_ledger(observed,extra),opened=len(extra))


def compare(root,path,report):
    ref=report["home_reference"]
    if path=="/":
        cards=root.evaluate("""n => Array.from(n.querySelectorAll('article.metric-card')).filter(k=>k.getClientRects().length).map(c=>{
          const v=c.querySelector('.metric-value').cloneNode(true);
          v.querySelectorAll('.sr-only').forEach(e=>e.remove());
          const norm=t=>t.replace(/\\s+/g,' ').trim();
          return [norm(c.querySelector('h2').innerText),norm(v.textContent),norm(c.querySelector('p').innerText)];
        })""")
        return home(cards,ref)
    if path=="/trading/tesoreria":
        observed=root.evaluate("""n => {
          const box=n.querySelector('[data-fund-ledger]');
          if (!box || !box.getClientRects().length) return {counts:[],items:[]};
          return {counts:Array.from(box.querySelectorAll('h3[data-fund-count]')).map(h=>Number(h.dataset.fundCount)),
            items:Array.from(box.querySelectorAll('details[data-fund-movement]')).map(item=>[
              item.dataset.fundInstrument,item.dataset.fundMovement,
              Object.fromEntries(Array.from(item.querySelectorAll('dt')).map(d=>[d.textContent.trim(),d.nextElementSibling.textContent.trim()]))])};
        }""")
        data=funds(observed,ref,report["after_roll"]["payments"])
        data["checks"]["all_visible_amounts"]=full_ledger(observed["items"],ref["book"][:len(ref["funds"])])
        data["matched"]=all(data["checks"].values())
        return data
    raise ValueError("unregistered surface")


def regression():
    from copy import deepcopy
    ref=dict(entry_authority=False,open=0,balances=dict(cash="720279.71221",equity="902394.84990361",exposure="1810.41"),
        results=[dict(strategy=hashlib.sha256(b"TEST").hexdigest(),n=1,net="-16.04338",fees="2.97")],
        funds=[["AAA","SETTLED"],["BBB","REDEEMED"]],totals=[1,12])
    cards=[["Caja disponible · ARS","720.279,71 ARS",""],["Patrimonio PAPER · ARS","902.394,85 ARS",""],
           ["Exposición · ARS","1.810,41 ARS",""],["Operaciones abiertas","0,00",""],
           ["PnL de cierres PAPER hoy · ARS · TEST","-16,04 ARS","Cerradas: 1 · Costos: 2.970"]]
    assert home(cards,ref)["matched"]
    broken=[cards[:-1],cards+[cards[1]],cards+[cards[-1]]]
    for index,col,text in ((0,1,"720.279,72 ARS"),(1,1,"902.394,85 USD"),(2,1,"0,00 ARS"),(3,1,"1,00"),
                           (4,0,PREFIX+"OTHER"),(4,1,"16,04 ARS"),(4,2,"Cerradas: 2 · Costos: 2.970"),
                           (4,2,"Cerradas: 1 · Costos: 2.971")):
        alt=deepcopy(cards)
        alt[index][col]=text
        broken.append(alt)
    assert not any(home(row,ref)["matched"] for row in broken)
    paid={"BBB":dict(gross_credit="1811.75",pnl_lifetime="0.250000")}
    state=dict(counts=[1,12],items=[["AAA","SETTLED",{}],["BBB","REDEEMED",{"Efectivo acreditado":"1.811,75 ARS","Resultado realizado":"0,25 ARS"}]])
    assert funds(state,ref,paid)["matched"]
    for field in ("count","state","amount","value","instrument","missing"):
        wrong=deepcopy(state)
        if field=="count":wrong["counts"][0]=2
        elif field=="state":wrong["items"][0][1]="REDEEM_REQUESTED"
        elif field=="amount":wrong["items"][1][2]["Efectivo acreditado"]="1.811,50 ARS"
        elif field=="value":wrong["items"][1][2]["Resultado realizado"]="0,00 ARS"
        elif field=="instrument":wrong["items"][0][0]="ZZZ"
        else:wrong["items"].pop()
        assert not funds(wrong,ref,paid)["matched"]
    test=[dict(symbol="ARS",state="REDEEMED",principal="1811.50",opened="2026-12-14T13:01:30+00:00",credit="1811.75",
               realized="0.25",credited="2026-12-16T13:02:26+00:00")]
    sample=[["ARS","REDEEMED",{"Suscripción":"14/12/2026 10:01:30 ART","Importe aplicado al ciclo":"1.811,50 ARS",
             "Efectivo acreditado":"1.811,75 ARS","Resultado realizado":"0,25 ARS","Acreditación":"16/12/2026 10:02:26 ART"}]]
    assert full_ledger(sample,test) and not full_ledger([],test)
    for k in sample[0][2]:
        wrong=deepcopy(sample)
        wrong[0][2][k]="0"
        assert not full_ledger(wrong,test)
    print("UI_NEGATIVE_CONTROLS",len(broken)+12)


if __name__=="__main__":
    assert __debug__
    regression()

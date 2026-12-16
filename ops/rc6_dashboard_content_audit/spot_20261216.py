"""Cross-check the exact spot contract, consumed book, tariff and admitted writer clock."""
from decimal import Decimal as D
import json
from pathlib import Path
import sys
from zipfile import ZipFile
from audit_replay_20261216 import read,verified
from control_20261216 import instant,index
from sensibilidad_20261216 import verify_source,costs
from rueda_20261216 import KEY,write,TZ

FAMILIES={'ACCIONES','CEDEARS','ETFS'}


def age(old, current):
    span=instant(current)-instant(old)
    return D(span.days*86400+span.seconds)+D(span.microseconds)/D(1000000)


def tariff(key,price_at):
    sym,fam,market,cur,term=key
    moment=instant(price_at)
    cost=costs.paper_cost_contract(fam,cur,moment,symbol=sym,market=market,settlement=term,market_data_channel="IOL_REST")
    assert not cost.binding_error(moment)
    return cost


def check(g,flow):
    p=g["lot"]
    key=g["key"]
    assert g["eq"] and g["evaluation_equal"] and g["gate"]=="OPENED_SIMULATED"
    assert g["exit"]==g["frozen_exit"] and g["exit"]["locked"] and g["exit"]["reason"]=="READY"
    assert p["same_quote"] and p["same_clock"] and p["equal"] and p["kind"]=="TRADE"
    assert p["admitted"]==g["exit"]["evaluated_at"]
    purchase,=[v for v in flow if v["side"]=="BUY_SIMULATED"]
    assert purchase["id"]==p["fill"] and purchase["at"]==p["admitted"]==purchase["opened"]
    assert all(z["key"]==[key[i] for i in (0,1,4,3,2)] and z["ref"]==p["ref"] for z in flow)
    at=p["admitted"]
    assert g["at"]==p["observed"] and age(p["book"],p["observed"])>=0 and age(p["trade"],p["observed"])>=0
    book,trade,elapsed=[age(p[k],at)for k in ("book","trade","observed")]
    assert 0<=elapsed<=book<=p["book_limit"] and 0<=trade<=p["trade_limit"]
    assert age(at,p["recorded"])>=0 and age(p["recorded"],p["committed"])>=0
    amount=D(purchase["quantity"])
    assert [purchase["quantity"],at] in p["buys"] and D(p["ask"])>0 and D(p["bid"])>0
    ceilings={k:D(v) for k,v in p.items() if k.startswith("qty_by_")}
    assert amount>0 and amount<=min(ceilings.values()) and amount>=D(p["minimum_quantity"])
    assert amount%D(p["contract_quantity_step"])==0
    assert amount<=D(p["ask_size"])
    multiplier=D(p["contract_cash_multiplier"])
    assert D(purchase["price"])==D(p["ask"])+D(purchase["slippage"])
    cost=tariff(key,at)
    assert cost.diagnostic()["policy_sha256"]==p["cost"]
    gross=D(purchase["price"])*amount*multiplier
    fee=cost.leg_cost(gross,decision_at=instant(at))
    assert fee==D(purchase["costs"])
    sold=proceeds=D(0)
    for sell in sorted(flow,key=lambda f:(instant(f["at"]),f["id"])):
        if sell==purchase:continue
        assert sell["side"]=="SELL_SIMULATED" and age(at,sell['at'])>=0
        qty=D(sell["quantity"])
        assert 0<qty<=amount-sold
        value=D(sell["price"])*multiplier*qty
        assert type(p["eligible"]) is bool
        close=instant(sell["at"])
        same=instant(at).astimezone(TZ).date()==close.astimezone(TZ).date()
        charged,discount=cost.sale_cost(buy_notional=gross,sell_notional=value,buy_quantity=amount,
                sell_quantity=qty,sold_quantity=sold,bought_at=instant(at),decision_at=close,
                intraday_eligible=p["eligible"] and same)
        assert charged==D(sell["costs"]) and discount>=0
        sold+=qty
        proceeds+=value-D(sell['costs'])
    assert sold<=amount
    pnl=None
    if purchase["state"]=="CLOSED":
        assert sold==amount
        pnl=proceeds-gross-fee
        assert pnl==D(purchase["net_pnl"])
    else:assert sold<amount
    return [g["id"],*key,p["fill"],p["observed"],g["clock"]["timing"].get("decision_at"),at,
            p["recorded"],p["committed"],book,trade,elapsed,p["book_limit"],p["trade_limit"],amount,
            "+".join(sorted(k[7:] for k,v in ceilings.items() if v==amount)),p["ask_size"],
            p["ask"],purchase["price"],fee,gross+fee,sold,proceeds,pnl,purchase["reason"],p["atomic"]]


def audit(data):
    g=data["gates_cut"]
    assert not g["issues"] and not g["truncated"] and g["entry_authority"] is False
    all_fills=index([f for f in data["decisions_today"]["fills"] if f["key"][1] in FAMILIES])
    verified=set()
    rows=[]
    for v in g["rows"]:
        if v["key"][1] not in FAMILIES or v["gate"]!="OPENED_SIMULATED":continue
        group=[f for f in all_fills.values() if f["ref"]==v["lot"]["ref"]]
        assert all(f["id"] not in verified for f in group)
        rows.append(check(v,group))
        verified.update(f["id"] for f in group)
    assert set(all_fills)==verified
    return rows


if __name__=="__main__":
    assert __debug__
    verify_source()
    runtime,path,digest,seq=sys.argv[1:]
    assert seq.isdigit()
    with ZipFile(runtime) as z:run=json.loads(z.read("runtime.json"))
    rows=audit(verified(read(path,digest),run))
    write(Path("spot_20261216_"+seq+".csv"),["decision_id",*KEY,"fill_id","observed_utc","decision_utc","admission_utc",
          "recorded_utc","committed_utc","book_age","last_trade_age","elapsed","book_limit","trade_limit","quantity",
          "sizing_limit","ask_size","ask","price","fee","debit","sold","proceeds","net_when_closed","reason","atomic_sha256"],rows)
    print("PASS",len(rows),"entries",sum(r[-3] is not None for r in rows),"closed")

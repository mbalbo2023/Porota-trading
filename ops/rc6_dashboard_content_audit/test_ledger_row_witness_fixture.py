"""Independent fixture for the read-only first-page SQL/visible text witness."""
from copy import deepcopy
from semantic_compare import ledger_row_witness,key

def visible(fields):
    return {"dialogs":[{"target":"row1","content":{"fields":list(fields.items())}}],"surface":{"text":"Fuente: paper_positions · AVAILABLE. El origen del registro identifica el productor declarado al conservar la decisión; la fuente de identidad y cotización identifica los recibos que acreditan esos datos o sólo el registro si faltan."}}

def run():
    stamp="2026-12-18T12:00:00+00:00"
    ident={"symbol":key("TEST"),"currency":"ARS","family":"CEDEARS","market":"BYMA","settlement":"CI","strategy":key("S1"),"opened":stamp}
    closed={**ident,"closed":stamp,"net":"-1.01","gross":"2.02","entry_cost":"1.00","exit_cost":"2.03","reason":key("TIME_EXIT")}
    opened={**ident,"quantity":"2","entry_price":"30.2","entry_cost":"1"}
    decision={"key":key("decision1"),"symbol":key("TEST"),"strategy":key("S1"),"at":stamp,"action":"HOLD","record_origin":"PRODUCTION_PAPER","reason":key("TIME_GATE")}
    snapshot={"position_rows":{"open":[opened],"today":[closed],"all":[closed]},"decision_rows":[decision]}
    expected={"row1":[]}
    common={"Moneda":"ARS","Familia":"CEDEARS","Instrumento":"TEST","Mercado":"BYMA","Settlement":"CI","Fuente":"PRODUCTION_PAPER"}
    close_fields={**common,"PnL neto":"Resultado negativo: -1,01 ARS","PnL bruto":"2,02 ARS","Costo de entrada":"1,00 ARS","Costo de salida":"2,03 ARS","Código del asiento de cierre":"TIME_EXIT","Cierre ART":"18/12/2026 09:00:00 ART"}
    open_fields={**common,"Apertura":"18/12/2026 09:00:00 ART","Estrategia":"S1","Cantidad original":"2,00","Precio de entrada":"30,20 ARS","Costos de entrada pagados":"1,00 ARS"}
    decision_fields={"ID de evidencia":"decision1","Instrumento":"TEST","Estrategia":"S1","Decisión":"18/12/2026 09:00:00 ART","Acción PAPER":"· HOLD","Origen del registro de decisión":"PRODUCTION_PAPER","Fuente de identidad y cotización":"paper_decisions + decision_evidence_snapshots","Motivo registrado":"TIME_GATE"}
    cases=(("/analitica/salidas",close_fields),("/en-vivo/posiciones",open_fields),("/en-vivo/decisiones",decision_fields),
           ("/en-vivo/cierres",{**close_fields,"Cierre":close_fields["Cierre ART"],"Apertura":close_fields["Cierre ART"],"Estrategia":"S1"}))
    for path,fields in cases:
        result=ledger_row_witness(visible(fields),expected,snapshot,path)
        assert result["matched"] and result["rows_compared"]==1 and result["source_fields_compared"]>=7, (path,result)
        for label in fields:
            if label=="Cierre ART" and path=="/en-vivo/cierres":
                continue
            assert not ledger_row_witness(visible({**fields,label:"WRONG"}),expected,snapshot,path)["matched"],(path,label)
        assert not ledger_row_witness(visible(fields),{},snapshot,path)["matched"]
        assert not ledger_row_witness(visible(fields),expected,snapshot,path,"currency=USD")["matched"]
        assert ledger_row_witness(visible(fields),expected,snapshot,path,"offset=0")["matched"]
    # #307 emitted the evidence dataset as "Fuente" but not raw record source.
    # Mixing both fields is rejected; the explicit differentiated labels pass.
    old={k:v for k,v in decision_fields.items() if k not in ("Origen del registro de decisión","Fuente de identidad y cotización")}
    old["Fuente"]="paper_decisions"
    assert not ledger_row_witness(visible(old),expected,snapshot,"/en-vivo/decisiones")["matched"]
    swapped={**decision_fields,"Origen del registro de decisión":decision_fields["Fuente de identidad y cotización"],
                             "Fuente de identidad y cotización":"PRODUCTION_PAPER"}
    assert not ledger_row_witness(visible(swapped),expected,snapshot,"/en-vivo/decisiones")["matched"]
    result=ledger_row_witness(visible(decision_fields),expected,snapshot,"/en-vivo/decisiones")
    assert result["matched"] and result["rendered_provenance_fields"]==1 and result["source_fields_compared"]==7
    empty=deepcopy(snapshot); empty["position_rows"]["today"]=[]
    item={"dialogs":[],"surface":{"text":"Sin registros en este scope. Fuente: paper_positions · AVAILABLE"}}
    result=ledger_row_witness(item,{},empty,"/en-vivo/cierres")
    assert result["matched"] and result["state"]=="EMPTY_SQL_CONFIRMED" and result["rows_compared"]==0
    assert not ledger_row_witness({"dialogs":[],"surface":{"text":"Fuente no disponible."}}, {},empty,"/en-vivo/cierres")["matched"]
    assert not ledger_row_witness(visible(close_fields),expected,empty,"/en-vivo/cierres")["matched"]
    print("LEDGER_ROW_WITNESS_FIXTURES PASS")

if __name__=="__main__": run()

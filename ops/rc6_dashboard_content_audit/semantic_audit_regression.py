"""Deterministic local witnesses. No network, credentials, or installed DB."""
from decimal import Decimal
import copy
import json
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path
from semantic_sql import OBSERVER,HOST
from semantic_compare import money, clock, key, home, interpret, full_ledger, family_scope_text, performance_scope_text, fi_detail_scope, trader_navigation_text
from semantic_visual_audit import experiment_reconciliation
from semantic_scope import SOURCES, classify, PAPER_SELECTION_ROUTES

def block(text="Campo de prueba"):
    return dict(text=text,review=[],structured=[],progress=[],clocks=[],tables=[],fields=[],explained=[])

def main():
    from rc6_trader_dashboard.navigation import CANONICAL_PATHS
    assert set(CANONICAL_PATHS)==set(SOURCES) and len(SOURCES)==53
    assert classify("/")["comparison_type"]=="SQL_BRACKET"
    assert "REFERENCE_CATALOG_COUNTS" in classify("/universo")["independently_compared_fields"]
    assert "SAMPLED_MOTIVE_SCOPE_TEXT" in classify("/trading")["rendered_semantic_fields"]
    assert classify("/analitica/experimentos")["comparison_type"]=="VISIBLE_TEXT_ARITHMETIC"
    for path in PAPER_SELECTION_ROUTES:
        assert "PAPER_OPERATIONAL_SELECTION" in classify(path)["source_classes"]
        assert "SHADOW_GENERATION" not in classify(path)["source_classes"]
        assert not classify(path)["independently_compared_fields"]
        cut=dict(title="Selección", columns=["Instrumento"], rows=1, links=[], menu="", sources=[
            "Fuente: operational-selection.json.gz · selección operativa PAPER · NO_VERIFICADO"])
        assert trader_navigation_text(path,"",cut,[])["matched"]
        assert not trader_navigation_text(path,"",{**cut,"sources":["Fuente: CURRENT.json · laboratorio SHADOW"]},[])["matched"]
    assert classify("/universo/familias?family_view=motores")["source_classes"]==("SHADOW_FAMILY_EXECUTION_RECEIPTS","SHADOW_GENERATION")
    assert classify("/riesgo/pnl")["source_classes"]==("paper_positions",)
    exit_columns=["Instrumento", "Liquidez de salida observada", "Cantidad remanente verificada", "Profundidad del lado de salida",
        "Precio de salida observado", "Reloj del libro de salida", "Supervisor de salida", "Detalle"]
    liquidity=dict(title="Liquidez de salida de posiciones PAPER · libro spot",columns=exit_columns,rows=1,links=[
        ["Consultar reserva y prioridad de lecturas de salida","/en-vivo/capacidad"]], menu="Liquidez & Salidas",sources=[])
    disclaimer="su unidad puede diferir de la del lote. Un libro fresco no acredita capacidad de cerrar todo el remanente ni continuidad de ejecución."
    details=[{k:"v" for k in exit_columns+["Unidad contractual", "Recepción del libro de salida", "Última supervisión", "Cobertura y lado de los libros"]}]
    assert trader_navigation_text("/riesgo/liquidez",disclaimer,liquidity,details)["matched"]
    assert not trader_navigation_text("/riesgo/liquidez",disclaimer,{**liquidity,"columns":exit_columns+["Cantidad original"]},details)["matched"]
    assert not trader_navigation_text("/riesgo/liquidez",disclaimer,liquidity,[])["matched"]
    assert trader_navigation_text("/riesgo/liquidez",disclaimer,{**liquidity,"rows":0},[])["matched"]
    pnl=dict(title="PnL por moneda · cierres PAPER",columns=["Moneda","PnL neto"],rows=0,links=[
        ["Consultar drawdown de cartera PAPER ARS · Rendimiento real","/analitica/contrafactuales?channel=rendimiento"]],menu="P&L realizado",sources=[])
    pnl_body="El resultado de cierres no es drawdown patrimonial."
    assert trader_navigation_text("/riesgo/pnl",pnl_body,pnl,[])["matched"]
    assert not trader_navigation_text("/riesgo/pnl",pnl_body,{**pnl,"menu":"P&L / Drawdown"},[])["matched"]
    assert not trader_navigation_text("/riesgo/pnl",pnl_body,{**pnl,"links":[]},[])["matched"]
    compile(HOST,"host","exec")
    compile(OBSERVER,"observer","exec")
    assert money("1234567.89","ARS")=="1.234.567,89 ARS"
    assert money("-0.03","USD")=="-0,03 USD"
    assert clock("2026-12-16T15:00:00+00:00")=="16/12/2026 12:00:00 ART"
    h=block()
    surface=block()
    surface["structured"]=[["foo","1234567.893","1.234.567,893"]]
    surface["clocks"]=[["16/12/2026 12:00:00 ART","2026-12-16T15:00:00+00:00"]]
    surface["fields"]=[["Win rate","55,5 %"]]
    d=block()
    d["fields"]=[["Ticker","TEST"],["Resultado","-5,00 ARS"]]
    item=dict(surface=surface,dialogs=[dict(target="row-1",content=d)],disclosures=[],
              detail_controls=1,disclosure_controls=0,failed=[])
    row={"row-1":[["Ticker","TEST"],["Resultado","-5,00 ARS"]]}
    assert interpret(item,row,h)["verified"]
    for label,raw,wrong in (("structured",["foo","123.45","123,44"],"numeric_mismatch"),
                            ("clocks",["16/12/2026 13:00:00 ART","2026-12-16T15:00:00+00:00"],"clock_mismatch"),
                            ("fields",["Win rate","200,0 %"],"win_mismatch")):
        broken=copy.deepcopy(item)
        broken["surface"][label].append(raw)
        r=interpret(broken,row,h)
        assert not r["verified"] and r[wrong]==1
    assert not interpret(item,{"row-1":[["Ticker","WRONG"]]},h)["verified"]
    assert not interpret({**item,"detail_controls":2},row,h)["verified"]
    snapshot={"balances":{"ARS":{"cash":"111.00","equity":"130.50","exposure":"19.50"}},
              "open":2,"today":{"groups":[dict(currency="ARS",strategy=key("EXAMPLE"),n=3,net="7",fees="0.50")]}}
    cards=[["Caja disponible · ARS","111,00 ARS","caja"],
           ["Patrimonio PAPER · ARS","130,50 ARS","patrimonio"],
           ["Exposición · ARS","19,50 ARS","exposición"],
           ["Operaciones abiertas","2,00","OPEN"],
           ["PnL de cierres PAPER hoy · ARS · EXAMPLE","7,00 ARS","Cerradas: 3 · Costos: 0.50"]]
    assert home(cards,snapshot)["matched"]
    wrong=copy.deepcopy(cards)
    wrong[0][1]="110,00 ARS"
    assert not home(wrong,snapshot)["matched"]
    fixture=[dict(symbol="EXAMPLE",state="REDEEMED",opened="2026-12-16T15:00:00+00:00",
        principal="100",credit="105",realized="5",credited="2026-12-17T15:00:00+00:00")]
    fields={"Suscripción":"16/12/2026 12:00:00 ART","Importe aplicado al ciclo":"100,00 ARS",
        "Efectivo acreditado":"105,00 ARS","Resultado realizado":"5,00 ARS","Acreditación":"17/12/2026 12:00:00 ART","Secuencia":"Suscripción → Rescate"}
    assert full_ledger([["EXAMPLE","REDEEMED",fields]],fixture)
    assert not full_ledger([["EXAMPLE","REDEEMED",{**fields,"Resultado realizado":"6,00 ARS"}]],fixture)
    scope={"summary":"Acumulado del laboratorio · 10 decisiones observadas · 8 casos registrados. Grupos con resultados medidos en el corte · 1. Última muestra conservada · 2 casos",
           "retained":"2","cards":[dict(size="2",heading="2 casos · 1 de 2 evaluaciones con puntaje",
            items=["5 min · 1 con medición · 1 sin horizonte cumplido o libro válido"])]}
    assert experiment_reconciliation(scope)["state"]=="RECONCILED"
    try:
        experiment_reconciliation({**scope,"retained":"9"})
    except ValueError:
        pass
    else:
        raise AssertionError("experiment count contradiction accepted")
    # Execute actual independent SQL on a newly generated, minimal SQLite
    # ledger with current self-contained clocks. Preserve its DB bytes.
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/"fixture.sqlite"
        now=(datetime.now(timezone.utc)-timedelta(minutes=3)).isoformat()
        with sqlite3.connect(path) as db:
            db.executescript("""
            CREATE TABLE observer_state(id,mode,real_orders_sent);
            INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
            CREATE TABLE trade_gate_evaluations(id,detail_json,decision_key,reason);
            CREATE TABLE paper_decisions(id,decision_key,symbol,strategy_version,decided_at,action,source,reason);
            CREATE TABLE financial_instrument_catalog(instrument_type);
            CREATE TABLE candidate_identity_v2(instrument_type,can_simulate,status);
            INSERT INTO financial_instrument_catalog VALUES ('ACCIONES'),('ACCIONESUSA'),('FCI_EXTERIOR'),('INDICES'),('FCI_LOCAL');
            INSERT INTO candidate_identity_v2 VALUES ('ACCIONES',1,'AVAILABLE'),('ACCIONESUSA',1,'AVAILABLE'),
                ('FCI_EXTERIOR',1,'AVAILABLE'),('INDICES',1,'AVAILABLE'),('FCI_LOCAL',1,'AVAILABLE');
            CREATE TABLE paper_positions(currency,asset_class,strategy_version,net_pnl,entry_cost,exit_cost,closed_at,source,status,symbol,market,settlement,opened_at,quantity,entry_price,gross_pnl,close_reason,paper_id);
            CREATE TABLE paper_equity_by_currency(id,measured_at,cash,exposure,equity,currency);
            CREATE TABLE paper_family_lifecycle(instrument,state,lifecycle_id,ledger_total,updated_at,family);
            CREATE TABLE paper_family_lifecycle_events(to_state,amount,occurred_at,lifecycle_id,family);
            """)
            for index,net in enumerate(("3.00","-1.00","0.00")):
                db.execute("INSERT INTO paper_positions VALUES ('ARS','CEDEARS','EXAMPLE',?,'0.1','0.2',?,'PRODUCTION_PAPER','CLOSED','TEST','BYMA','CI',?,'1','100',?,'TIME_EXIT',?)",(net,now,now,str(Decimal(net)+Decimal(".3")),str(index)))
            db.execute("INSERT INTO paper_positions VALUES ('ARS','CEDEARS','EXAMPLE','0','0','0',NULL,'PRODUCTION_PAPER','OPEN','TEST','BYMA','CI',?,'1','100',NULL,NULL,'open')",(now,))
            db.execute("INSERT INTO paper_decisions VALUES (1,'decision1','TEST','EXAMPLE',?,'HOLD','PRODUCTION_PAPER','TIME_GATE')",(now,))
            db.execute("INSERT INTO paper_equity_by_currency VALUES(1,?,'111','19.5','130.5','ARS')",(now,))
            db.execute("INSERT INTO paper_family_lifecycle VALUES('FCI_TEST','REDEEMED','a','5',?,'FCI')",(now,))
            for state,amount in (("SUBSCRIBE_REQUESTED","-100"),("SETTLED","0"),("REDEEM_REQUESTED","0"),("REDEEMED","105")):
                db.execute("INSERT INTO paper_family_lifecycle_events VALUES(?,?,?,'a','FCI')",(state,amount,now))
            fact=dict(emergency_position_locked=dict(spot=1,futures=2,funds=3,total=6,cap=7,as_of=now),
                    performance_lineage=dict(git_sha="fixture",candidate_tree_sha="tree",source_status="FROZEN_CANDIDATE_PYTHON_CLOSURE_VERIFIED"))
            db.execute("INSERT INTO trade_gate_evaluations VALUES(1,?,'decision1','TIME_GATE')",(json.dumps(fact),))
        before=path.read_bytes()
        # Stub only deployed identity/database-path boundary; actual query and
        # decimal aggregation remain unmodified. No real deployed data used.
        code="import sys,types,os\nfrom pathlib import Path\nm=types.ModuleType('cg_paper_workspace');m.database_path=lambda:Path("+repr(str(path))+");sys.modules['cg_paper_workspace']=m\n"
        code+="os.environ.update(POROTA_BUILD_SHA='fixture',POROTA_CANDIDATE_TREE_SHA='tree',POROTA_RC6_MARKET_PROVIDER='IOL_REST',EXECUTION_MODE='SIMULATION',REAL_ORDER_CAPABILITY='BLOCKED')\n"
        c=subprocess.run([sys.executable,"-B","-c",code+OBSERVER,"fixture","tree"],capture_output=True,text=True,check=True)
        result=json.loads(c.stdout)
        assert result["query_only"] and result["real_orders_sent"]==0 and path.read_bytes()==before
        actual=result["snapshot"]
        assert actual["open"]==1
        assert actual["decision_rows"][0]["record_origin"]=="PRODUCTION_PAPER"
        assert "source" not in actual["decision_rows"][0]
        assert actual["capacity"]["state"]=="OBSERVED" and actual["capacity"]["total"]==6
        perf=actual["latest"]["currencies"]["ARS"]
        assert perf["n"]==3 and perf["wins"]==1 and Decimal(perf["net"])==2 and Decimal(perf["fees"])==Decimal("0.9")
        assert actual["book"]["redeemed"][0]["realized"]=="5"
        assert actual["catalog"]["paper"]["ACCIONES"]=={"n":1,"ledger":1,"ready":1}
        assert actual["catalog"]["paper"]["FCI"]=={"n":1,"ledger":1,"ready":1}
        assert actual["catalog"]["reference"]["ACCIONES_USA"]=={"n":1,"labels":["ACCIONESUSA"]}
        panel={"title":"Referencias SHADOW fuera de las 10 familias PAPER",
            "text":"Estos inventarios no otorgan admisión ni se suman a las variantes de ejecución PAPER.",
            "items":[{"links":[[label,"/instrumentos?family="+label] for label in row["labels"]],
                      "text":" · ".join(row["labels"])+f" · {row['n']} variantes del inventario. SHADOW; sin admisión PAPER"}
                      for row in actual["catalog"]["reference"].values()]}
        body="Motivo observado del corte · muestra de hasta 256 registros del ciclo · no es la causa de toda la familia"
        dialogues=[{"Familia":f,"Variantes en catálogo":str(row["n"]),"Aptas en el registro de catálogo":str(row["ready"])}
                   for f,row in actual["catalog"]["paper"].items()]
        assert family_scope_text(panel,body,dialogues,[],actual,"/trading")["matched"]
        coverage_body="Cobertura PAPER por familia · catálogo y escáner. Son universos con relojes propios. Los pares son datos de cobertura, no admisión ni ejecución PAPER."
        coverage_body=coverage_body.replace("Son universos", "son universos")
        coverage_dialogs=[{**d,"Variantes en el registro de aptitud":str(actual["catalog"]["paper"][d["Familia"]]["ledger"]),
            **{label:"v" for label in ("Variantes elegibles IOL", "Seleccionadas en el ciclo", "Pares frescos", "Corte del escáner", "Último inventario de origen", "Evaluación original de candidatos")}} for d in dialogues]
        assert family_scope_text(panel,coverage_body,coverage_dialogs,[],actual,"/universo/familias")["matched"]
        broken=copy.deepcopy(coverage_dialogs);broken[0]["Variantes en el registro de aptitud"]="999"
        assert not family_scope_text(panel,coverage_body,broken,[],actual,"/universo/familias")["matched"]
        assert not family_scope_text(panel,body,dialogues,[],actual,"/universo/familias")["matched"]
        cov=dict(title="Cobertura PAPER por familia · catálogo y escáner",columns=["Familia", "Variantes en catálogo", "Variantes en el registro de aptitud", "Aptas en el registro de catálogo", "Variantes elegibles IOL", "Seleccionadas en el ciclo", "Pares frescos"],rows=10,menu="Familias",sources=[],links=[
            ["Ver seguimiento PAPER por familia","/trading"],["Ver observación SHADOW","/trading?family_view=shadow"],
            ["Resultados SHADOW por familia","/trading?family_view=motores"],["Fuentes por familia","/trading?family_view=fuentes"]])
        assert trader_navigation_text("/universo/familias",coverage_body,cov,coverage_dialogs)["matched"]
        assert not trader_navigation_text("/universo/familias",coverage_body,{**cov,"title":"Seguimiento PAPER por familia"},coverage_dialogs)["matched"]
        assert not trader_navigation_text("/universo/familias",coverage_body,{**cov,"links":cov["links"]+[cov["links"][0]]},coverage_dialogs)["matched"]
        wrong=copy.deepcopy(panel)
        wrong["items"][0]["text"]=wrong["items"][0]["text"].replace("1 variantes","2 variantes")
        assert not family_scope_text(wrong,body,dialogues,[],actual,"/trading")["matched"]
        assert not family_scope_text(panel,body,dialogues+[{"Familia":"INDICES","Variantes en catálogo":"1"}],[],actual,"/trading")["matched"]
        assert not family_scope_text(panel,"Motivo",dialogues,[],actual,"/trading")["matched"]
        perf_body="Versión del motor. El agregado por familia y versión del motor incluye todos los resultados, también los de pruebas de liquidez. No es una medición de ventaja económica por objetivo de estrategia."
        perf_rows=[{"Moneda":"ARS","Familia":"CEDEARS","Versión del motor":"EXAMPLE","Cierres":"3",
                    "PnL neto":"2,00 ARS","Costos":"0,90 ARS","Win rate":"33,33 %"}]
        assert performance_scope_text(perf_body,perf_rows,actual)["matched"]
        wrong_label=[{k if k!="Versión del motor" else "Estrategia":v for k,v in perf_rows[0].items()}]
        assert not performance_scope_text(perf_body.replace("Versión del motor","Estrategia"),wrong_label,actual)["matched"]
        assert not performance_scope_text(perf_body,[{**perf_rows[0],"Versión del motor":"WRONG"}],actual)["matched"]
        detail=block()
        disclaimer="Permiso para probar liquidez en PAPER, sin pronóstico de ganancia."
        detail["fields"]=[["Alcance económico acreditado","Prueba de liquidez PAPER"],["Objetivo de la admisión",disclaimer],
                           ["Neto al bid registrado · escenario, no cierre","-1,00 ARS"],["Economía prevista en la entrada",disclaimer]]
        assert fi_detail_scope({"dialogs":[{"content":detail}]})["matched"]
        detail["fields"][-1][-1]="Ganancia prevista"
        assert not fi_detail_scope({"dialogs":[{"content":detail}]})["matched"]
        assert fi_detail_scope({"dialogs":[]})["sample_state"]=="NO_VISIBLE_SAMPLE"
    from test_semantic_conceptual import run as conceptual_regression
    conceptual_regression()
    print("SEMANTIC_AUDIT_LOCAL_FIXTURES PASS")

if __name__=="__main__":
    main()

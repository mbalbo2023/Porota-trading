"""Positive and negative rendered-scope witnesses. No DB or host writes."""
from copy import deepcopy
import json
from urllib.parse import urlencode

from semantic_conceptual import CONCEPTUAL_COMPARISONS, conceptual_text
from semantic_scope import classify


def link(market="BYMA", settlement="A-24HS", currency="ARS"):
    return "/analitica/anual?" + urlencode({"identity":json.dumps(["GGAL","ACCIONES",market,currency,settlement]),
        "price_basis":"RAW","adjustment_basis":"RAW_NO_ADJUSTMENT"})


def row(market="BYMA", settlement="A-24HS", currency="ARS", annual=False):
    return {"Ticker":"GGAL","Familia":"ACCIONES","Mercado":market,"Moneda":currency,
            ("Liquidación" if annual else "Plazo de liquidación"):settlement,
            ("Base" if annual else "Base de precio"):"RAW","Ajuste":"RAW_NO_ADJUSTMENT"}


def test_no_independent_source_claim_for_any_conceptual_route():
    for path in CONCEPTUAL_COMPARISONS:
        result=classify(path)
        assert result["comparison_type"]=="VISIBLE_TEXT_STRUCTURE"
        assert not result["independently_compared_fields"] and not result["other_fields_source_verified"]


def test_history_two_variants_cannot_swap_or_repeat_links():
    for annual in (False,True):
        path="/analitica/anual" if annual else "/analitica/historico"
        title="Seleccionar serie anual" if annual else "Cobertura de series históricas"
        records=[row(annual=annual),row(settlement="INMEDIATA",annual=annual)]
        surface={"title":title,"columns":list(records[0]),"rows":2,
                 "series_links":[["a",link()],["b",link(settlement="INMEDIATA")]]}
        proof=conceptual_text(path,"",surface,records)
        assert proof["matched"] and proof["visible_keys_compared"]==2 and not proof["independent_source_verified"]
        for incorrect in (
            {**surface,"series_links":[["a",link()],["b",link()]]},
            {**surface,"series_links":[["a",link()],["b",link(market="BCBA",settlement="INMEDIATA")]]},
            {**surface,"series_links":[["a",link()],["b","/analitica/anual?identity=GGAL"]]},
        ):
            assert not conceptual_text(path,"",incorrect,records)["matched"]
        assert not conceptual_text(path,"",surface,[records[0]])["matched"]
        empty={**surface,"rows":0,"series_links":[]}
        absent=conceptual_text(path,"",empty,[])
        assert absent["matched"] and absent["sample_state"]=="NO_EXACT_VISIBLE_SAMPLE" and absent["visible_keys_compared"]==0
        ref={**surface,"rows":1,"series_links":[["ref",link(currency="UNKNOWN")]]}
        result=conceptual_text(path,"",ref,[row(currency="NO_VERIFICADO",annual=annual)])
        assert result["matched"] and result["sample_state"]=="NO_EXACT_VISIBLE_SAMPLE"


def test_contract_and_evidence_without_selection_only_prove_scope():
    for path,title,purpose in (
        ("/instrumentos/contrato","Condiciones del contrato por fuente","sus condiciones contractuales por fuente"),
        ("/instrumentos/evidencia","Evidencia por fuente y versión","la procedencia, versión y validación de sus recibos"),
    ):
        surface={"title":title,"choose":True}
        proof=conceptual_text(path,purpose,surface,[])
        assert proof["matched"] and proof["sample_state"]=="NO_EXACT_CONTRACT_SELECTED"
        assert not conceptual_text(path,purpose,{**surface,"title":"Contrato"},[])["matched"]
        assert not conceptual_text(path,"",surface,[])["matched"]


def test_selected_receipt_views_do_not_duplicate_fields_or_cross_the_identity():
    identity=json.dumps(["GGAL","ACCIONES","BYMA","ARS","A-24HS"])
    contract="Condiciones del contrato por fuente"
    evidence="Evidencia por fuente y versión"
    common={"Fuente contractual":"PPI","Fecha de la versión del documento":"FECHA",
            "Ticker":"GGAL","Familia":"ACCIONES","Mercado":"BYMA","Moneda":"ARS","Settlement":"A-24HS"}
    for path,title,target,fields,body in (
        ("/instrumentos/contrato",contract,"/instrumentos/evidencia",
         {**common,"Datos del recibo contractual":"VN 100"},"sin convertirlos en autorización de entrada"),
        ("/instrumentos/evidencia",evidence,"/instrumentos/contrato",
         {**common,"Validación del recibo":"Hash concilia","Hash de evidencia":"HASH","Autoridad de entrada":"NO_VERIFICADO"},
         "No acredita por sí sola aptitud operativa"),
    ):
        surface={"title":title,"choose":False,"rows":1,"selected_identity":identity,
                 "contract_links":[["ver",target+"?"+urlencode({"identity":identity})]]}
        assert conceptual_text(path,body,surface,[fields])["matched"]
        assert not conceptual_text(path,body,surface,[{**fields,"Settlement":"INMEDIATA"}])["matched"]
        altered={**fields,("Hash de evidencia" if path.endswith("contrato") else "Datos del recibo contractual"):"DUPLICADO"}
        assert not conceptual_text(path,body,surface,[altered])["matched"]
        assert not conceptual_text(path,body,{**surface,"contract_links":[["ver",target+"?identity=GGAL"]]},[fields])["matched"]
        other=json.dumps(["GGAL","ACCIONES","BYMA","ARS","INMEDIATA"])
        assert not conceptual_text(path,body,{**surface,"contract_links":[["ver",target+"?"+urlencode({"identity":other})]]},[fields])["matched"]


def test_all_fixed_income_links_and_shared_desks():
    from rc6_trader_dashboard.family_execution import FAMILY_NAMES
    actual=[["Resultados SHADOW de "+FAMILY_NAMES[f],"/trading?"+urlencode({"family_view":"motores","family":f})]
            for f in ("BONOS","LETRAS","OBLIGACIONES")]
    assert conceptual_text("/trading/renta-fija","",{"model_links":actual},[])["matched"]
    assert not conceptual_text("/trading/renta-fija","",{"model_links":[actual[0],actual[-1]]},[])["matched"]
    cards={}
    for f in ("ACCIONES","CEDEARS","ETFS"):
        cards[f]=[["Mesa Equity Spot · acciones, CEDEARs y ETF","/trading/equity-spot"]]
    for f in ("FUTUROS","OPCIONES"):
        cards[f]=[["Mesa de derivados · futuros y opciones","/trading/derivados"]]
    for f in ("BONOS","LETRAS","OBLIGACIONES","CAUCIONES","FCI"):
        cards[f]=[["Motor de "+f,"/trading?"+urlencode({"family_view":"motores","family":f})]]
    path="/trading?inversion=cartera"
    body="agrupan varias familias, sin un filtro oculto"
    assert conceptual_text(path,body,{"family_cards":cards},[])["matched"]
    wrong=deepcopy(cards)
    wrong["CEDEARS"][0][0]="Motor de CEDEARs"
    assert not conceptual_text(path,body,{"family_cards":wrong},[])["matched"]
    wrong=deepcopy(cards)
    wrong["FUTUROS"][0][1]+="?family=FUTUROS"
    assert not conceptual_text(path,body,{"family_cards":wrong},[])["matched"]

def run():
    test_no_independent_source_claim_for_any_conceptual_route()
    test_history_two_variants_cannot_swap_or_repeat_links()
    test_contract_and_evidence_without_selection_only_prove_scope()
    test_selected_receipt_views_do_not_duplicate_fields_or_cross_the_identity()
    test_all_fixed_income_links_and_shared_desks()

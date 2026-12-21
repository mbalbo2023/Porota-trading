"""Regression: four rates plus denominators and mixed cost bases; no host."""
from copy import deepcopy
from semantic_compare import signal_rows_from_text,key

DISCLAIMER=("SHADOW mide variaciones del bid posterior al horizonte, no cierres de cartera. "
            "El neto es una sensibilidad de costos PAPER y no garantiza un fill. Las tasas cuentan "
            "evaluaciones con dato válido sobre su propio denominador. Si hay bases de costo mixtas, se "
            "informan sus tamaños por separado; no son una única tarifa. Los insumos repetidos no son "
            "independientes. No comparar con el win rate de cierres PAPER. AUC y calibración OOS "
            "requieren una muestra independiente.")
IDENT=["EXAMPLE","ACCIONES","A-24HS","ARS","BYMA"]
import json,hashlib
digest=hashlib.sha256(json.dumps(IDENT,ensure_ascii=True,separators=(",",":")).encode()).hexdigest()
source=dict(status="OBSERVED",generation_id="a"*64,visible_hot_page=[
    dict(identity_sha256=digest,family="ACCIONES",currency="ARS",strategy="SCALPING_BASELINE",
         variant="microstructure:v1",horizon_seconds=900,entry_hour_art=14,distinct_market_inputs=3,path_censored=3,
         gross_positive=3,gross_denominator=3,candidate_gross_positive=1,candidate_gross_denominator=1,
         modeled_net_positive=0,modeled_net_denominator=3,candidate_net_positive=0,candidate_net_denominator=1,
         net_cost_basis_counts={"FROZEN_VERSIONED_PAPER_COST_CONTRACT":1,"LEGACY_GENERIC_FAMILY_SENSITIVITY":2},
         net_candidate_cost_basis_counts={"LEGACY_GENERIC_FAMILY_SENSITIVITY":1})])
fields={"Identidad exacta":" · ".join(IDENT),"Familia":"ACCIONES","Moneda":"ARS","Estrategia":"SCALPING_BASELINE",
        "Variante":"microstructure:v1","Variante de cohorte":"microstructure:v1","Horizonte (s)":"900,00","Hora de entrada ART":"14",
        "Entradas de mercado distintas":"3","Trayectorias censuradas":"3","Generación":"a"*64,
        "Observaciones medidas":"3","Positivas bruto":"100,00 %","Candidatas medidas bruto":"1","Positivas bruto de candidatas":"100,00 %",
        "Con neto modelado":"3","Positivas neto modelado":"0,00 %","Candidatas con neto modelado":"1","Positivas neto modelado de candidatas":"0,00 %",
        "Bases de costo y denominadores":"Contrato PAPER congelado: 1 (candidatas: 0); Sensibilidad genérica: 2 (candidatas: 1)"}
def evaluate(s=source,f=fields,text=DISCLAIMER):
    return signal_rows_from_text([list(f.items())],text,s)
assert evaluate()["matched"]
for name,wrong in (("Positivas neto modelado","100,00 %"),("Positivas bruto","1,00 %"),
                   ("Positivas bruto de candidatas","0,00 %"),("Positivas neto modelado de candidatas","100,00 %"),
                   ("Con neto modelado","4"),("Candidatas con neto modelado","0"),("Observaciones medidas","4"),
                   ("Candidatas medidas bruto","2"),("Bases de costo y denominadores","Sensibilidad genérica: 3 (candidatas: 1)"),
                   ("Generación","b"*64),("Identidad exacta","V · ACCIONES · A-24HS · ARS · BYMA")):
    assert not evaluate(f={**fields,name:wrong})["matched"],name
assert not evaluate(text=DISCLAIMER.replace("No comparar con el win rate de cierres PAPER.",""))["matched"]
zero=deepcopy(source)
r=zero["visible_hot_page"][0]
r.update(modeled_net_denominator=0,candidate_net_denominator=0,net_cost_basis_counts={},net_candidate_cost_basis_counts={})
empty={**fields,"Con neto modelado":"0","Candidatas con neto modelado":"0",
       "Positivas neto modelado":"Sin observaciones medidas en este denominador.",
       "Positivas neto modelado de candidatas":"Sin observaciones medidas en este denominador.",
       "Bases de costo y denominadores":"Sin neto medido"}
assert evaluate(zero,empty)["matched"]
assert not evaluate(zero,{**empty,"Positivas neto modelado":"0,00 %"})["matched"]
bad=deepcopy(source)
bad["visible_hot_page"][0]["net_cost_basis_counts"]["LEGACY_GENERIC_FAMILY_SENSITIVITY"]=3
assert not evaluate(bad)["matched"]
print("SIGNAL_SEMANTIC_FIXTURE PASS")

# The legacy cost model retains measured net even if its method is unaccredited.
legacy=deepcopy(source)
legacy["visible_hot_page"][0]["net_cost_basis_counts"]={"FROZEN_VERSIONED_PAPER_COST_CONTRACT":1,"LEGACY_BASIS_NO_VERIFICADO":2}
legacy["visible_hot_page"][0]["net_candidate_cost_basis_counts"]={"LEGACY_BASIS_NO_VERIFICADO":1}
legacy_fields={**fields,"Bases de costo y denominadores":"Contrato PAPER congelado: 1 (candidatas: 0); Base de costos histórica sin método acreditado: 2 (candidatas: 1)"}
assert evaluate(legacy,legacy_fields)["matched"]
assert not evaluate(legacy,{**legacy_fields,"Bases de costo y denominadores":"Contrato PAPER congelado: 1 (candidatas: 0); Base histórica SIN_RECIBO_PUBLICADO: 2 (candidatas: 1)"})["matched"]
assert not evaluate(legacy,{**legacy_fields,"Bases de costo y denominadores":"Contrato PAPER congelado: 1 (candidatas: 0); Base de costos histórica sin método acreditado: 2 (candidatas: 0)"})["matched"]
print("LEGACY_COST_BASIS_TEXT_FIXTURE PASS")

"""Exercise the report boundary offline before connecting to the dashboard."""
import json
from vista_20261216 import summarize, measured_cases


def test_reduction():
    raw={"text":"AL30 Prueba de liquidez PAPER \n detalle local MUST_NOT_APPEAR",
         "progress":[["M2","VERIFIED_CURRENT","4/4 criterios"],["M10","BLOCKED_BY_POLICY","Fuera del avance PAPER"],
                     ["M0","MUST_NOT_APPEAR","MUST_NOT_APPEAR"],["MUST_NOT_APPEAR","CURRENT","1/1 criterios"]],
         "explained":[["Texto","PASS","ok"], ["Texto","MUST_NOT_APPEAR","MUST_NOT_APPEAR"]],
         "tables":[dict(headings=['a','b'],rows=[['MUST_NOT_APPEAR','v']])]}
    dialog=dict(raw,text="MELI venta NaN")
    item=dict(surface=raw,dialogs=[dict(content=dialog,nested=1)],disclosures=[],detail_controls=1,
              disclosure_controls=0,failed=[])
    r=summarize(item,["AO28","AL30","MELI"])
    assert r["apparent_render_errors"]==["NaN"] and "MUST_NOT_APPEAR" not in json.dumps(r)
    assert r["progress"]=={"M0":["OTHER",None],"M2":["VERIFIED_CURRENT","4/4"],"M10":["BLOCKED_BY_POLICY",None]}
    assert r["read"]==r["controls"]==r["nested"]==1 and r["expanded"]==0 and r["tables"]==[[2,1]]
    assert r["shown"]==["AL30","MELI"] and r["terms"]["Prueba de liquidez PAPER"]==1
    assert r["statuses"]=={"PASS":2,"OTHER":2}
    print("PASS menu and detail aggregation, progress labels, rendering checks, privacy")


if __name__=="__main__":
    assert __debug__
    test_reduction()
    base=dict(summary="Acumulado del laboratorio · 4 decisiones observadas · 2 casos registrados.\n"
                      "Grupos con resultados medidos en el corte · 1.\nÚltima muestra conservada · 2 casos",
              retained="2",cards=[dict(size="2",heading="2 casos · 2 de 6 evaluaciones con puntaje",
                          items=["30 min · 1 con medición · 0 sin horizonte cumplido o libro válido · 1 sin otra evidencia necesaria"])])
    assert measured_cases(base)["cards"][0]["horizons"]=={1800:[1,0,1]}
    assert measured_cases(dict(summary="",retained=None))["state"]=="NO_VERIFICADO"
    for x in (dict(base,retained="3"),dict(base,cards=[]),dict(base,cards=[
                  dict(base["cards"][0],items=["60 s · 2 con medición · 1 sin horizonte cumplido o libro válido"])])):
        try:measured_cases(x)
        except AssertionError:pass
        else:raise AssertionError("unreconciled experiment")
    print("PASS laboratory sample and horizon rollups")

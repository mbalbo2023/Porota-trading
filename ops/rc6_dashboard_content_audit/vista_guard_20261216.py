"""Exercise the report boundary offline before connecting to the dashboard."""
import json
from vista_20261216 import summarize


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

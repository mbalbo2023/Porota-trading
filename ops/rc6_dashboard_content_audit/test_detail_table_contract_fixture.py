"""Synthetic read-only detail evidence: first ten per table, actual visible title/row fields."""
from copy import deepcopy
from semantic_compare import detail_title_and_table_coverage

def fixture(n,m):
    tables=[]; dialogs=[]
    for group,size in enumerate((n,m)):
        rows=[]
        for i in range(1,size+1):
            symbol=f"SYNTH-{group}-{i}"
            target=f"t{group}-{i}"
            label=f"Detalle fila {i} · {symbol}"
            values=[["Instrumento",symbol],["Moneda","ARS"],["Cierre","18/12/2026 15:20:00 ART"],["PnL neto","-2,50 ARS"]]
            rows.append(dict(index=i,buttons=[dict(target=target,label=label)],values=values))
            dialogs.append(dict(target=target,label=label,title=label,content={"fields":[*values,["Costos","1,00 ARS"]]}))
        tables.append({"rows":rows})
    return tables,dict(dialogs=dialogs)

tables,observed=fixture(12,3)
result=detail_title_and_table_coverage(tables,observed)
assert result["matched"] and result["table_first10_required"]==13 and result["table_first10_opened"]==13
assert result["titles_compared"]==15 and result["named_titles_bound"]==13
for bad in (
    lambda item:item["dialogs"].pop(9),
    lambda item:item["dialogs"][0].update(title="Detalle fila 1 · WRONG"),
    lambda item:item["dialogs"][0]["content"]["fields"][1].__setitem__(1,"USD"),
    lambda item:item["dialogs"][0]["content"]["fields"][2].__setitem__(1,"19/12/2026 15:20:00 ART"),
    lambda item:item["dialogs"][0]["content"]["fields"][3].__setitem__(1,"+2,50 ARS"),
):
    copy=deepcopy(observed);bad(copy)
    assert not detail_title_and_table_coverage(tables,copy)["matched"]
# Same mistaken button and title must not pass if title doesn't identify the row.
wrong_t,wrong_e=deepcopy(tables),deepcopy(observed)
wrong_t[0]["rows"][0]["buttons"][0]["label"]="Detalle fila 1 · WRONG"
wrong_e["dialogs"][0]["label"]=wrong_e["dialogs"][0]["title"]="Detalle fila 1 · WRONG"
assert not detail_title_and_table_coverage(wrong_t,wrong_e)["matched"]
empty_t,empty_e=fixture(0,0)
empty=detail_title_and_table_coverage(empty_t,empty_e)
assert empty["matched"] and empty["tables_without_data_rows"]==2 and empty["table_first10_required"]==0
print("DETAIL_TABLE_TITLE_CONTRACT_FIXTURE PASS")

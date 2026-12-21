"""Execute the actual table reader JS against a collapsed nested mock DOM.
Chromium-like retained layout boxes cannot count the collapsed table.
No claim that this fixture substitutes for browser interaction.
"""
import json
import subprocess
from semantic_compare import table_detail_expectations

class Capture:
    def evaluate(self,source):
        return source

code=table_detail_expectations(Capture())
program=r'''
const read=eval(process.argv[1]); globalThis.getComputedStyle=()=>({visibility:'visible'});
const root={parentElement:null,querySelectorAll(selector){return selector==='table'?[baseline,nested]:[];}};
function detail(parent){let d={parentElement:parent,tagName:'DETAILS',open:false,children:[]};
  d.children=[{tagName:'SUMMARY',contains(n){return n===this;},parentElement:d}];return d}
const outer=detail(root),inner=detail(outer);
function table(parent){
 let t={parentElement:parent,getClientRects(){return [1];},closest(){return null;},querySelectorAll(sel){return [row]}};
 let row={parentElement:t,getClientRects(){return [1];},closest(){return null;},querySelectorAll(sel){return sel.includes('button')?[button]:[cell]}};
 let button={parentElement:row,getClientRects(){return [1]},closest(){return null;},getAttribute(){return 'target'},innerText:'Detalle fila 1 · TEST'};
 let cell={parentElement:row,getClientRects(){return [1]},closest(){return null;},dataset:{label:'Instrumento'},innerText:'TEST'};
 return t;
}
const baseline=table(root),nested=table(inner);
let a=read(root);outer.open=true;let b=read(root);inner.open=true;let c=read(root);
if(a.length!==1||b.length!==1||c.length!==2||c[1].rows[0].values[0][1]!=='TEST') throw Error("COLLAPSED_TABLE_DENOMINATOR");
console.log(JSON.stringify({a:a.length,b:b.length,c:c.length}));
'''
result=json.loads(subprocess.run(["node","-e",program,code],check=True,capture_output=True,text=True).stdout)
assert result=={"a":1,"b":1,"c":2}
print("DISCLOSURE_TABLE_FIXTURE CLOSED 1; OUTER_OPEN 1; BOTH_OPEN 2")

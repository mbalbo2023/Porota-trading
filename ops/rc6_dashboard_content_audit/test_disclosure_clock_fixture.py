"""Exact JS extractor fixture: CSS boxes may survive collapsed details.
No browser or provider calls; known browser layout condition explicitly simulated.
Old and patched extractor run unchanged in JS against the same node snapshot;
clock rendering comes from the installed-code tree, not fabricated raw receipts.
"""
import ast
import json
from pathlib import Path
import subprocess
from html.parser import HTMLParser

from rc6_trader_dashboard.components import value_html, Field
from semantic_compare import interpret

class Time(HTMLParser):
    def __init__(self):
        super().__init__()
        self.shown = ""
        self.raw = None
    def handle_starttag(self, tag, attrs):
        if tag == "time":
            self.raw = dict(attrs)["datetime"]
    def handle_data(self, data):
        self.shown += data

def read_js(path):
    return next(ast.literal_eval(x.value) for x in ast.parse(path.read_text()).body
                if isinstance(x, ast.Assign) and any(isinstance(t,ast.Name) and t.id=="TEXT" for t in x.targets))

new = read_js(Path(__file__).with_name("read_dashboard.py"))
# The original exact helper predicate, all other fields and collectors equal.
old = new.replace("const visible = node => legacyVisible(node) && !coveredByClosedDisclosure(node);",
                  "const visible = node => legacyVisible(node);")
dates = ["2026-11-01T03:00:00+00:00","2026-11-30T20:00:00+00:00","2026-12-10T03:00:00+00:00",
         "2026-12-01T03:00:00+00:00","2026-12-20T18:00:00+00:00","2026-12-11T03:00:00+00:00"]
tuples = []
for date in dates:
    parser=Time()
    parser.feed(value_html({"at":date},Field("at","Fecha","datetime")))
    assert parser.raw == date
    tuples.append([parser.shown,parser.raw])
js=r'''
const args=JSON.parse(process.argv[1]);
const old=eval(args.old), fixed=eval(args.new);
globalThis.getComputedStyle=()=>({visibility:"visible"});
// Chromium-like observation for a time under collapsed disclosure: layout
// box + visible computed style, but innerText blank while content collapsed.
function makeDetail(raws) {
  const detail={tagName:"DETAILS",open:false,parentElement:null,children:[],innerText:"Ver evidencia",
    querySelectorAll(sel) { return sel==="time"?nodes:[]; }};
  const summary={tagName:"SUMMARY",parentElement:detail,contains(n){return n===this||n.parentElement===this}};
  detail.children=[summary];
  const nodes=raws.map(([shown,dateTime])=>({tagName:"TIME",parentElement:detail,dateTime,
    get innerText(){return detail.open?shown:"";},getClientRects(){return [1];},closest(){return null;}}));
  detail.nodes=nodes;
  return detail;
}
const details=[makeDetail(args.tuples.slice(0,3)),makeDetail(args.tuples.slice(3))];
const root={innerText:"Rendimiento mensual",querySelectorAll(sel){return sel==="time"?details.flatMap(d=>d.nodes):[];}};
details.forEach(d=>d.parentElement=root);
function run(extract){
  const surface=extract(root);
  const disclosures=details.map(d=>{d.open=true;const row=extract(d);d.open=false;return row;});
  return {surface,disclosures,dialogs:[],failed:[],detail_controls:0,disclosure_controls:2};
}
const red=run(old),green=run(fixed);
details[0].open=true;
const opened=fixed(details[0]);
details[0].open=false;
const summary=details[0].children[0];
const summaryClock={tagName:"TIME",parentElement:summary,dateTime:args.tuples[0][1],
  innerText:args.tuples[0][0],getClientRects(){return [1];},closest(){return null}};
details[0].nodes.push(summaryClock);
const summaryVisible=fixed(root);
if (summaryVisible.clocks.length!==1 || opened.clocks.length!==3) throw Error("VISIBLE_CLOCK_WAS_DROPPED");
console.log(JSON.stringify({red,green}));
'''
result=json.loads(subprocess.run(["node","-e",js,json.dumps({"old":old,"new":new,"tuples":tuples})],
                                check=True,capture_output=True,text=True).stdout)
header=dict(text="header", structured=[],clocks=[],fields=[],tables=[],progress=[],explained=[])
red=interpret(result["red"],{},header)
green=interpret(result["green"],{},header)
assert red["clocks_compared"]==12 and red["clock_mismatch"]==6 and not red["verified"]
assert green["clocks_compared"]==6 and green["clock_mismatch"]==0 and green["verified"]
assert green["closed_disclosure_clocks_excluded"]==6 and green["closed_disclosure_clocks_blank"]==6
# A genuinely incorrect opened clock must still fail after patch.
result["green"]["disclosures"][0]["clocks"][0][0]="01/11/2026 00:01:00 ART"
bad=interpret(result["green"],{},header)
assert bad["clock_mismatch"]==1 and not bad["verified"]
print("CLOSED_DISCLOSURE_CLOCK_FIXTURE RED 6/12; GREEN 0/6; VISIBLE_BAD_CLOCK_REJECTED")

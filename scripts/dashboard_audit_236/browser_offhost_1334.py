from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from threading import Thread
from pathlib import Path
from urllib.parse import parse_qs,urlsplit
import tempfile,importlib.util,shutil,json
import pytest
from playwright.sync_api import BrowserType
from rc6_trader_dashboard.routes import build_page
import scripts.rc6_dashboard_playwright_postdeploy as d
import learning_verify as v
s=importlib.util.spec_from_file_location("fixture_close","tests/test_rc6_counterfactual_close.py")
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
with tempfile.TemporaryDirectory() as tmp, pytest.MonkeyPatch.context() as patch:
    gen=m.source.__wrapped__(Path(tmp),patch);path,db=next(gen)
    for k in range(10): m.add(db,k,change=m.native_spot_clock)
    def late(payload):
        m.native_spot_clock(payload)
        payload["quote_used"]["book_at"]=m.NOW.isoformat()
    for k in range(10,13): m.add(db,k,change=late)
    db.commit()
    m.close.materialize(at=m.NOW)
    class App(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def do_GET(self):
            vals=urlsplit(self.path)
            if vals.path=='/favicon.ico':
                self.send_error(404);return
            doc,_=build_page(vals.path,{k:v[0] for k,v in parse_qs(vals.query).items()},path)
            self.send_response(200);self.send_header('Content-Type','text/html; charset=utf-8');self.end_headers()
            self.wfile.write(doc.encode())
    @contextmanager
    def fixture_tunnel(*args):
        with ThreadingHTTPServer(("127.0.0.1",0), App) as srv:
            thread=Thread(target=srv.serve_forever,daemon=True);thread.start()
            try: yield 'http://127.0.0.1:'+str(srv.server_address[1])
            finally: srv.shutdown();thread.join()
    original=BrowserType.launch
    def linux_chromium(self,**options):
        options.pop('channel',None)
        return original(self,executable_path=shutil.which('google-chrome') or '/usr/bin/chromium',**options)
    patch.setattr(d,'dashboard_tunnel',fixture_tunnel)
    patch.setattr(BrowserType,'launch',linux_chromium)
    results=v.browser({},{"comparisons":26,"counts":dict.fromkeys(v.OUTCOMES,0)|{"WOULD_CONFIRM":20,"INSUFFICIENT_EVIDENCE":6}})
    Path("chromium-counterfactual.json").write_text(json.dumps(results,indent=2)+"\n")
    print(json.dumps(results))
    gen.close()

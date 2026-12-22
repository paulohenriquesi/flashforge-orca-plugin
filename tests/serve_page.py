"""Abre a aba do plugin num navegador comum, ligada ao plugin real + impressora simulada.

Uso:  python tests/serve_page.py   e abra http://127.0.0.1:8765/
Na aba, conecte com IP 127.0.0.1, serie SNTEST0001 e check code abc123
(valores falsos, so existem na impressora simulada de run_tests.py).
"""
import json, os, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
HERE = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(HERE, "run_tests.py"), encoding="utf-8").read().split("# ------------------------------------------------------------------ 1. G-code")[0]
exec(compile(src, "setup", "exec"))          # define c5, P, srv (impressora simulada)
P["detail"]["cameraStreamUrl"] = ""
page = c5.C5Page(); lock = threading.Lock()
BRIDGE = """<script>
(function(){ var hs=[]; window.orca={postMessage:function(d){fetch('/msg',{method:'POST',body:JSON.stringify(d)});},
  onMessage:function(cb){hs.push(cb);}};
  setInterval(function(){fetch('/poll').then(function(r){return r.json();}).then(function(l){l.forEach(function(m){hs.forEach(function(h){h(m);});});});},300);
  document.documentElement.style.cssText='--orca-bg:#fff;--orca-fg:#262e30;--orca-muted:#6b6b6b;--orca-accent:#009688;--orca-accent-fg:#fff;--orca-border:#dbdbdb;--orca-font:"Segoe UI",sans-serif';
})();</script>"""
class W(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def out(self, raw, ctype):
        self.send_response(200); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
    def do_GET(self):
        if self.path == "/poll":
            with lock: msgs, page.sent = page.sent, []
            return self.out(json.dumps(msgs).encode(), "application/json")
        html = page.get_ui().replace("<style>", BRIDGE + "<style>", 1)
        self.out(html.encode("utf-8"), "text/html; charset=utf-8")
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with lock: page.on_message(json.loads(body))
        self.out(b"{}", "application/json")
print("mock printer port", c5.API_PORT, flush=True)
ThreadingHTTPServer(("127.0.0.1", 8765), W).serve_forever()

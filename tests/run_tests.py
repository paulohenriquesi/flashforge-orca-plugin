"""Testes offline do plugin: modulo `orca` simulado + impressora simulada (HTTP local).

Uso:  python tests/run_tests.py            (testa creator5/creator5.py)
      python tests/run_tests.py <arquivo>  (testa outro arquivo)
Nao precisa do OrcaSlicer nem da impressora. Sai com codigo 1 se algo falhar.
"""
import base64, json, os, sys, tempfile, threading, time, types, zipfile, importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(HERE), "creator5", "creator5.py")
WORK = tempfile.mkdtemp(prefix="creator5-test-")      # nada e gravado dentro do repositorio
STORE = os.path.join(WORK, "storage"); os.makedirs(STORE)
os.environ["C5_STORAGE"] = STORE
sys.path.insert(0, os.path.join(HERE, "stub"))
import orca
spec = importlib.util.spec_from_file_location("creator5", PLUGIN)
c5 = importlib.util.module_from_spec(spec); spec.loader.exec_module(c5)

FAILS = []
def check(name, cond, extra=""):
    print(("ok   " if cond else "FAIL ") + name + (("  -> " + str(extra)) if (extra != "" and not cond) else ""))
    if not cond: FAILS.append(name)

# ------------------------------------------------------------------ impressora simulada
SERIAL, CODE = "SNTEST0001", "abc123"
P = {"detail": {
        "pid": 40, "name": "Minha C5", "model": "Creator 5", "firmwareVersion": "1.9.2", "status": "ready",
        "nozzleTemps": [25.0, 26.0, 24.5, 25.5], "nozzleTargetTemps": [0, 0, 0, 0], "platTemp": 30.0, "platTargetTemp": 0,
        "chamberTemp": -108, "printFileName": "", "printProgress": 0.0, "printLayer": 0, "targetPrintLayer": 0,
        "estimatedTime": 0.0, "printDuration": 0, "lightStatus": "close", "autoShutdown": "close", "autoShutdownTime": 0,
        "zAxisCompensation": 0.0, "chamberFanSpeed": 0, "coolingFanSpeed": 0, "nozzleCnt": 4, "printSpeedAdjust": 100,
        "cameraStreamUrl": "http://127.0.0.1:8080/?action=stream",
        "matlStationInfo": {"slotCnt": 4, "currentSlot": 0, "currentLoadSlot": 0, "slotInfos": [
            {"slotId": 1, "hasFilament": True, "materialName": "PLA", "materialColor": "#FFFFFF"},
            {"slotId": 2, "hasFilament": True, "materialName": "PETG", "materialColor": "#F82D29"},
            {"slotId": 3, "hasFilament": False, "materialName": "", "materialColor": ""},
            {"slotId": 4, "hasFilament": True, "materialName": "SILK", "materialColor": "#4CAAF8"}]}},
     "files": {"antigo.gcode": b"G28\n"}, "uploads": [], "prints": [], "controls": [], "busy_once": False}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def reply(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200); self.send_header("Content-Type", "appliation/json")
        self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0); body = self.rfile.read(n)
        if self.path == "/uploadGcode":
            names = [k for k in self.headers.keys()]
            if self.headers.get("serialNumber") != SERIAL or self.headers.get("checkCode") != CODE:
                return self.reply({"code": 1, "message": "mismatch"})
            if P["busy_once"]:
                P["busy_once"] = False
                return self.reply({"code": 2, "message": "busy"})
            if len(body) < n: return
            ctype = self.headers.get("Content-Type"); boundary = ctype.split("boundary=")[1].encode()
            part = body.split(b"--" + boundary)[1]
            head, _, data = part.partition(b"\r\n\r\n"); data = data[:-2]
            fname = head.split(b'filename="')[1].split(b'"')[0].decode()
            P["files"][fname] = data
            P["uploads"].append({"name": fname, "headers": names, "printNow": self.headers.get("printNow"),
                                 "fileSize": int(self.headers.get("fileSize")), "len": len(data),
                                 "mm": self.headers.get("materialMappings")})
            return self.reply({"code": 0, "message": "Success"})
        try: j = json.loads(body)
        except ValueError: return self.reply({"code": -1, "message": "bad"})
        if j.get("serialNumber") != SERIAL or j.get("checkCode") != CODE:
            return self.reply({"code": 1, "message": "mismatch"})
        d = P["detail"]
        if self.path == "/detail": return self.reply({"code": 0, "message": "Success", "detail": d})
        if self.path == "/gcodeList": return self.reply({"code": 0, "message": "Success", "gcodeList": sorted(P["files"])})
        if self.path == "/gcodeThumb":
            if j.get("fileName") not in P["files"]: return self.reply({"code": 3, "message": "nf"})
            return self.reply({"code": 0, "message": "Success", "imageData": base64.b64encode(b"PNG").decode()})
        if self.path == "/printGcode":
            if j.get("fileName") not in P["files"]: return self.reply({"code": 3, "message": "nf"})
            if not isinstance(j.get("levelingBeforePrint"), bool): return self.reply({"code": -1, "message": "param"})
            P["prints"].append(j); d["status"] = "printing"; d["printFileName"] = j["fileName"]; d["printProgress"] = 0.25
            d["estimatedTime"] = 3600.0
            return self.reply({"code": 0, "message": "Success"})
        if self.path == "/control":
            pl = j.get("payload") or {}; cmd, a = pl.get("cmd"), pl.get("args") or {}
            P["controls"].append(pl)
            if cmd == "lightControl_cmd": d["lightStatus"] = a["status"]
            elif cmd == "temperatureCtl_cmd":
                assert len(a["nozzles"]) == 4
                for i, v in enumerate(a["nozzles"]):
                    if v >= 0: d["nozzleTargetTemps"][i] = v
                if a.get("platform", -200) >= 0: d["platTargetTemp"] = a["platform"]
                if a.get("platform") == -100: d["platTargetTemp"] = 0
            elif cmd == "printerCtl_cmd":
                if a.get("speed", -200) != -200: d["printSpeedAdjust"] = a["speed"]
                if a.get("zAxisCompensation", -200) != -200: d["zAxisCompensation"] = a["zAxisCompensation"]
                if a.get("coolingFan", -200) != -200: d["coolingFanSpeed"] = a["coolingFan"]
            elif cmd == "jobCtl_cmd":
                d["status"] = {"pause": "paused", "continue": "printing", "cancel": "cancel"}[a["action"]]
            elif cmd == "stateCtrl_cmd": d["status"] = "ready"
            elif cmd == "msConfig_cmd":
                s = d["matlStationInfo"]["slotInfos"][a["slot"] - 1]; s["materialName"] = a["mt"]; s["materialColor"] = a["rgb"]
            return self.reply({"code": 0, "message": "Success"})
        self.reply({"code": -1, "message": "?"})

srv = ThreadingHTTPServer(("127.0.0.1", 0), H); c5.API_PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

# ------------------------------------------------------------------ 1. G-code
GC = (b"; HEADER_BLOCK_START\n; filament: 1,8\n; T7 no comentario\nM140 S60\nM106 P101 S0 ; L+R\nM106 P2 S0\nM104 S220\n"
      b"T0\nM109 S220 T0\nG1 X1 E1\nM104 S215 T7 ; preaquece\nT7\nM109 S215 T7\nG1 X2 E1\n  T0 ; volta\nM104 S0 T7\n"
      b"M104 S0 T1\nM104 S200 T5\nG1 X10 Y10 T7junk\nTIMELAPSE_TAKE_FRAME\nM106 S255\n; EXECUTABLE_BLOCK_END\n")
src = os.path.join(WORK, "plate.gcode"); open(src, "wb").write(GC)
tmf = os.path.join(WORK, "job.3mf")
with zipfile.ZipFile(tmf, "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("Metadata/plate_2.gcode", b"T1\nG1 X0\n"); z.writestr("Metadata/plate_1.gcode", GC); z.writestr("3D/3dmodel.model", b"<x/>")
check("scan gcode puro", c5.scan_tools(src) == [0, 7], c5.scan_tools(src))
check("scan 3mf placa 1", c5.scan_tools(tmf, 1) == [0, 7])
check("scan 3mf placa 2", c5.scan_tools(tmf, 2) == [1])
check("scan sem linha T", (open(os.path.join(WORK, "one.gcode"), "wb").write(b"G28\nG1 X1\n"), c5.scan_tools(os.path.join(WORK, "one.gcode")))[1] == [0])
out = os.path.join(WORK, "out.gcode")
n = c5.rewrite_gcode(tmf, out, {0: 0, 7: 3}, 1); res = open(out, "rb").read().split(b"\n")
exp = GC.replace(b"M104 S215 T7 ; preaquece", b"M104 S215 T3 ; preaquece").replace(b"\nT7\n", b"\nT3\n") \
        .replace(b"M109 S215 T7", b"M109 S215 T3").replace(b"M104 S0 T7", b"M104 S0 T3") \
        .replace(b"M104 S200 T5", b"; [creator5] removido: M104 S200 T5")
got = open(out, "rb").read()
check("rewrite 8->4 corpo", got.startswith(exp), got[:len(exp)] )
check("rewrite conta 5 linhas", n == 5, n)
check("rewrite nota final", b"T0->T0, T7->T3" in got)
check("comentario/ventoinha intactos", b"; T7 no comentario\n" in got and b"M106 P101 S0 ; L+R\n" in got and b"G1 X10 Y10 T7junk\n" in got and b"M104 S0 T1\n" in got)
n0 = c5.rewrite_gcode(tmf, out, {0: 0, 7: 7}, 1)
check("identidade nao altera", n0 == 0 and open(out, "rb").read() == GC)
c5.rewrite_gcode(tmf, out, {0: 3, 7: 0}, 1); sw = open(out, "rb").read()
check("troca cruzada", b"\nT3\nM109 S220 T3\n" in sw and b"M104 S215 T0 ; preaquece\nT0\nM109 S215 T0" in sw and b"  T3 ; volta\n" in sw, sw)
crlf = os.path.join(WORK, "crlf.gcode"); open(crlf, "wb").write(b"T7\r\nM109 S200 T7\r\nG1 X1\r\n")
c5.rewrite_gcode(crlf, out, {7: 2}); check("CRLF preservado", open(out, "rb").read().startswith(b"T2\r\nM109 S200 T2\r\nG1 X1\r\n"))

check("dialog mapping", c5.parse_dialog_mapping("[0,-1,-1,-1,-1,-1,-1,3]") == {0: 1, 7: 4})
check("dialog mapping lixo", c5.parse_dialog_mapping("x") == {} and c5.parse_dialog_mapping("") == {})
R = c5.resolve_mapping
check("resolve: dialogo", R([0, 7], {0: 1, 7: 4}, {}, "auto") == {0: 1, 7: 4})
check("resolve: tabela cobre", R([0, 7], {0: 1}, {"8": 4}, "auto") == {0: 1, 7: 4})
check("resolve: modo tabela vence", R([0, 7], {0: 1, 7: 2}, {"8": 4}, "table") == {0: 1, 7: 4})
check("resolve: identidade", R([0, 2], {}, {}, "auto") == {0: 1, 2: 3})
try: R([0, 7], {}, {}, "auto"); check("resolve: sem slot -> erro", False)
except c5.C5Error as e: check("resolve: sem slot -> erro", "filamento 8" in str(e))
try: r = R([0, 4], {4: 1}, {}, "auto"); check("resolve: identidade ocupada -> erro", False, r)
except c5.C5Error as e: check("resolve: identidade ocupada -> erro", "filamento 1" in str(e), str(e))
check("safe_name", c5.safe_name("Peça ção.gcode.3mf") == "Pe_a _o.gcode" and c5.safe_name("") == "orca_job.gcode", c5.safe_name("Peça ção.gcode.3mf"))
G = c5.job_temp_grants
check("temp windows", G({"TMP": "C:\\Users\\x\\AppData\\Local\\Temp", "TMPDIR": "/nao"}, True) == ["C:\\Users\\x\\AppData\\Local\\Temp\\orcaslicer_model\\*"], G({"TMP": "C:\\T"}, True))
check("temp macos", G({"TMPDIR": "/var/folders/ab/T/"}, False) == ["/var/folders/ab/T/orcaslicer_model/*", "/private/var/folders/ab/T/orcaslicer_model/*"], G({"TMPDIR": "/var/folders/ab/T/"}, False))
check("temp linux sem variavel", G({}, False) == ["/tmp/orcaslicer_model/*", "/private/tmp/orcaslicer_model/*"] and G({}, True) == [])
check("clean_host", c5.clean_host(" http://192.168.0.5:8898/x ") == "192.168.0.5" and c5.clean_host("192.168.0.9") == "192.168.0.9")

# ------------------------------------------------------------------ 2. pacote + aba
orca.REG["plugin"]().register_capabilities()
perms = orca.REG["perms"]
check("capabilities registradas", [c.__name__ for c in orca.REG["caps"]] == ["C5Page", "C5Agent"])
check("perms sem ip: sem rede", perms.get("network") == [] and perms.get("threading") is True and perms["fs_read"] == c5.job_temp_grants(os.environ), perms)
page = c5.C5Page(); agent = c5.C5Agent()
def last(kind):
    for m in reversed(page.sent):
        if m.get("type") == kind: return m
def wait(fn, t=6.0):
    end = time.time() + t
    while time.time() < end:
        if fn(): return True
        time.sleep(0.05)
    return False
check("html tem bridge", "window.orca.postMessage" in page.get_ui() and page.get_name() == "Creator 5")
page.on_message({"type": "ready"})
st = last("state"); check("estado inicial offline", st and st["online"] is False and st["cfg"]["has_code"] is False)
check("estado e JSON puro", json.loads(json.dumps(st)) == st)
page.on_message({"type": "connect", "ip": "127.0.0.1", "serial": SERIAL, "code": "errado"})
check("codigo errado -> mensagem", any(m.get("type") == "toast" and "check code" in m["text"] for m in page.sent), [m for m in page.sent if m.get("type") == "toast"])
page.on_message({"type": "connect", "ip": "http://127.0.0.1/", "serial": SERIAL, "code": CODE})
st = last("state"); check("conecta", st["online"] and st["detail"]["name"] == "Minha C5" and st["cfg"]["ip"] == "127.0.0.1")
check("codigo nao vai para a pagina", CODE not in json.dumps(st))
saved = json.load(open(os.path.join(STORE, "settings.json")))
check("settings salvos", saved["ip"] == "127.0.0.1" and saved["code"] == CODE)
page.on_message({"type": "connect", "ip": "127.0.0.1", "serial": SERIAL, "code": ""})
check("codigo vazio mantem o salvo", last("state")["online"])
page.on_message({"type": "cmd", "name": "light", "value": True})
check("luz", wait(lambda: last("state")["detail"]["lightStatus"] == "open"))
page.on_message({"type": "cmd", "name": "nozzle", "index": 2, "value": "210"})
check("bico 3 a 210", wait(lambda: last("state")["detail"]["nozzleTargetTemps"] == [0, 0, 210, 0]), P["detail"]["nozzleTargetTemps"])
tc = [c for c in P["controls"] if c["cmd"] == "temperatureCtl_cmd"][-1]["args"]
check("bico: outros -200", tc["nozzles"] == [-200, -200, 210, -200] and tc["platform"] == -200, tc)
page.on_message({"type": "cmd", "name": "bed", "value": "60"}); check("mesa 60", wait(lambda: last("state")["detail"]["platTargetTemp"] == 60))
page.on_message({"type": "cmd", "name": "bed", "value": "0"}); check("mesa desliga", wait(lambda: last("state")["detail"]["platTargetTemp"] == 0))
page.on_message({"type": "cmd", "name": "speed", "value": "120"}); check("velocidade", wait(lambda: last("state")["detail"]["printSpeedAdjust"] == 120))
pc = [c for c in P["controls"] if c["cmd"] == "printerCtl_cmd"][-1]["args"]
check("printerCtl sentinelas", pc == {"zAxisCompensation": -200.0, "speed": 120, "chamberFan": -200, "coolingFan": -200}, pc)
page.on_message({"type": "cmd", "name": "zoffset", "value": "-0.050"}); check("offset z", wait(lambda: last("state")["detail"]["zAxisCompensation"] == -0.05))
page.on_message({"type": "cmd", "name": "slot", "value": True, "slot": 3, "material": "PETG", "color": "#21CC3D"})
check("slot editado", wait(lambda: last("state")["detail"]["matlStationInfo"]["slotInfos"][2]["materialColor"] == "#21CC3D"))
page.on_message({"type": "files"}); check("lista arquivos", wait(lambda: last("files") and last("files")["list"] == ["antigo.gcode"]))
page.on_message({"type": "thumb", "name": "antigo.gcode"}); check("previa", wait(lambda: last("thumb") and last("thumb")["data"]))
page.on_message({"type": "set", "values": {"map_table": {"8": 4, "2": "9", "x": 1}, "slot_mode": "free", "map_mode": "zzz", "timelapse": 1}})
cfg = last("state")["cfg"]; check("set valida", cfg["map_table"] == {"8": 4} and cfg["slot_mode"] == "free" and cfg["map_mode"] == "auto" and cfg["timelapse"] is True, cfg)
page.on_message({"type": "set", "values": {"slot_mode": "real", "timelapse": False}})

# ------------------------------------------------------------------ 3. agente
got = {"local_message": [], "local_connect": [], "ssdp": []}
agent.set_on_local_message_fn(lambda d, m: got["local_message"].append((d, json.loads(m))))
agent.set_on_local_connect_fn(lambda s, d, m: got["local_connect"].append((s, d, m)))
agent.set_on_ssdp_msg_fn(lambda m: got["ssdp"].append(json.loads(m)))
for s in ("set_on_message_fn", "set_on_user_message_fn", "set_on_printer_connected_fn", "set_on_subscribe_failure_fn", "set_server_callback", "set_queue_on_main_fn"):
    check(s, getattr(agent, s)(None) == 0)
info = agent.get_agent_info(); check("agent info", info.id == "creator5_lan")
check("discovery antes de conectar: calado", agent.start_discovery(True, False) is True and got["ssdp"] == [])
check("selected", agent.set_user_selected_machine("127.0.0.1") == 0 and agent.get_user_selected_machine() == "127.0.0.1")
NS = types.SimpleNamespace
check("connect_printer", agent.connect_printer(NS(dev_id="127.0.0.1", host="127.0.0.1", port="", username="", password="", use_ssl=False, ca_file="")) == 0 and got["local_connect"] == [(0, "127.0.0.1", "0")])
check("discovery depois de conectar", agent.start_discovery(True, False) is True and got["ssdp"][0]["dev_id"] == "127.0.0.1" and got["ssdp"][0]["dev_type"] == "Flashforge-Creator-5")
check("pushall", agent.send_message_to_printer("127.0.0.1", json.dumps({"pushing": {"command": "pushall", "sequence_id": "1"}}), 0, 0) == 0)
check("get_version", agent.send_message_to_printer("127.0.0.1", json.dumps({"info": {"command": "get_version", "sequence_id": "2"}}), 0, 0) == 0)
ver = [m for d, m in got["local_message"] if "info" in m][-1]["info"]
check("versao", ver["module"][0] == {"name": "ota", "sw_ver": "1.9.2", "hw_ver": "", "sn": SERIAL}, ver)
push = [m for d, m in got["local_message"] if "print" in m][-1]["print"]
trays = push["ams"]["ams"][0]["tray"]
check("push status", push["command"] == "push_status" and push["gcode_state"] == "IDLE" and push["home_flag"] == 256 and push["bed_temper"] == 30.0, push)
check("push trays real", [t["tray_type"] for t in trays] == ["PLA", "PETG", "", "PLA"] and trays[1]["tray_color"] == "F82D29FF" and push["ams"]["tray_exist_bits"] == "B", (trays, push["ams"]["tray_exist_bits"]))
check("slot vazio placeholder", trays[2].get("tray_slot_placeholder") == "1")
c5.HUB.settings()["slot_mode"] = "free"; fr = json.loads(c5.build_push(c5.HUB.detail, "free"))["print"]["ams"]
check("push trays livre", [t["tray_type"] for t in fr["ams"][0]["tray"]] == ["", "", "", ""] and fr["tray_exist_bits"] == "F", fr)
c5.HUB.settings()["slot_mode"] = "real"
check("verify_job", agent.start_send_gcode_to_sdcard(NS(project_name="verify_job", filename="x"), None, None, None) == 0)

def params(**kw):
    base = dict(dev_id="127.0.0.1", task_name="", project_name="Cubo çã", filename=tmf, plate_index=1, ams_mapping="[0,-1,-1,-1,-1,-1,-1,3]",
                task_bed_leveling=True, task_flow_cali=False, task_record_timelapse=False, task_use_ams=True)
    base.update(kw); return NS(**base)
stages = []
rc = agent.start_local_print(params(), lambda s, c, t: stages.append((s, c, t)), lambda: False)
check("print rc 0", rc == 0, (rc, stages[-3:], c5.HUB.last_job))
up = P["uploads"][-1]
check("upload nome/tamanho", up["name"] == "Cubo.gcode" and up["fileSize"] == up["len"], up)
check("upload cabecalhos com caixa", all(h in up["headers"] for h in ("serialNumber", "checkCode", "fileSize", "printNow", "levelingBeforePrint")) and up["printNow"] == "false" and up["mm"] is None, up["headers"])
sent = P["files"]["Cubo.gcode"]
check("upload remapeado", b"\nT3\nM109 S215 T3\n" in sent and b"T7\n" not in sent.replace(b"T7junk", b"").replace(b"; T7 no comentario", b""), sent)
pj = P["prints"][-1]
check("printGcode", pj["fileName"] == "Cubo.gcode" and pj["levelingBeforePrint"] is True and pj["timeLapseVideo"] is False, pj)
check("printGcode mapeamento identidade", [(m["toolId"], m["slotId"]) for m in pj["materialMappings"]] == [(0, 1), (3, 4)], pj["materialMappings"])
check("estagios", stages[0][0] == 0 and any(s == 1 and c == 100 for s, c, _ in stages) and stages[-1] == (6, 100, "1"), stages)
check("staging apagado", not os.path.exists(os.path.join(STORE, "job.gcode")))
check("push RUNNING", wait(lambda: any("print" in m and m["print"]["gcode_state"] == "RUNNING" and m["print"]["mc_percent"] == 25 and m["print"]["mc_remaining_time"] == 60 for d, m in got["local_message"])))
check("aba ve ultimo envio", wait(lambda: (last("state") or {}).get("last_job") and last("state")["last_job"]["mapping"] == [{"filament": 1, "slot": 1}, {"filament": 8, "slot": 4}]))
check("stop via orca", agent.send_message_to_printer("127.0.0.1", json.dumps({"print": {"command": "stop"}}), 0, 0) == 0 and wait(lambda: P["detail"]["status"] == "cancel"))

# ocupada -> libera mesa -> tenta de novo ; so envio (sem imprimir)
P["busy_once"] = True; nprints = len(P["prints"])
rc = agent.start_send_gcode_to_sdcard(params(project_name="So Envio.gcode.3mf"), None, None, None)
check("send-only com ocupada", rc == 0 and P["uploads"][-1]["name"] == "So Envio.gcode" and len(P["prints"]) == nprints and any(c["cmd"] == "stateCtrl_cmd" for c in P["controls"]), (rc, c5.HUB.last_job))
# dialogo sem mapeamento + filamento 8 sem tabela -> erro claro
c5.HUB.update_settings({"map_table": {}}); stages.clear()
rc = agent.start_local_print(params(ams_mapping=""), lambda s, c, t: stages.append((s, c, t)), lambda: False)
check("sem slot -> erro com estagio 7", rc == -1 and stages[-1][0] == 7 and "filamento 8" in stages[-1][2], (rc, stages))
# tabela resolve
c5.HUB.update_settings({"map_table": {"8": 2}})
rc = agent.start_local_print(params(ams_mapping="", project_name="tab"), None, None)
check("tabela 8->2", rc == 0 and b"\nT1\nM109 S215 T1\n" in P["files"]["tab.gcode"], rc)
# cancelamento
rc = agent.start_local_print(params(project_name="canc"), None, lambda: True)
check("cancelado", rc == c5.ERR_CANCELED and "canc.gcode" not in P["files"], rc)
# offline
c5.API_PORT = 1; rc = agent.start_local_print(params(project_name="off"), lambda s, c, t: stages.append((s, c, t)), None)
check("offline -> erro", rc == -1 and stages[-1][0] == 7, (rc, stages[-1]))
c5.API_PORT = srv.server_address[1]
check("bind_detect", agent.bind_detect("127.0.0.1", "secure", NS()) == 0 and agent.request_bind_ticket() == (0, ""))
check("thread unica", sum(t.name == "creator5-poll" for t in threading.enumerate()) == 1)
agent.on_unload(); page.on_unload(); check("para a thread", wait(lambda: not c5.HUB.thread.is_alive(), 8))

# recarga: ip salvo vira permissao declarada
c5.HUB.cfg = None; orca.REG["plugin"]().register_capabilities()
check("perms com ip salvo", orca.REG["perms"]["network"] == ["http://127.0.0.1"], orca.REG["perms"])
print("\nFALHAS:", FAILS if FAILS else "nenhuma")
sys.exit(1 if FAILS else 0)

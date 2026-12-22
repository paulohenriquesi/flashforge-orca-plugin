# /// script
# requires-python = ">=3.12"
# dependencies = []
#
# [tool.orcaslicer.plugin]
# name = "Creator 5"
# description = "Aba de dispositivo e envio com mapeamento de filamentos para a FlashForge Creator 5 / 5 Pro (API local, porta 8898)."
# author = "ph3dmaker"
# version = "0.1.0"
# ///
"""Plugin OrcaSlicer para a FlashForge Creator 5 / 5 Pro.

Duas capacidades:

* ``C5Page``  - aba "Creator 5" na janela principal (status, controles, slots,
  arquivos, tabela de mapeamento).
* ``C5Agent`` - agente de impressora por tras dos botoes Imprimir / Enviar do
  Orca. Recebe o mapeamento filamento -> slot do dialogo de impressao, troca os
  numeros de ferramenta no G-code (ex.: T7 -> T3) e envia para a impressora.

So usa a biblioteca padrao. A API da impressora nao e oficial: a referencia e
github.com/Parallel-7/flashforge-api-docs (firmware 1.9.x).
"""
import base64
import http.client
import json
import os
import re
import threading
import time
import zipfile

import orca

VERSION = "0.1.0"
API_PORT = 8898
CAM_PORT = 8080
AGENT_ID = "creator5_lan"
TOOLS = 4                       # a Creator 5 tem 4 cabecas / slots
MAX_FILAMENTS = 16              # linhas da tabela de mapeamento na aba

# Paleta e materiais que a impressora aceita em msConfig_cmd (texto exato).
PALETTE = [
    ["Branco", "#FFFFFF"], ["Amarelo", "#FFF245"], ["Verde claro", "#DEF578"],
    ["Verde", "#21CC3D"], ["Verde escuro", "#167A4B"], ["Petróleo", "#156682"],
    ["Ciano", "#24E4A0"], ["Azul claro", "#7BD9F0"], ["Azul", "#4CAAF8"],
    ["Azul escuro", "#2E54DD"], ["Roxo", "#48358C"], ["Violeta", "#A341F7"],
    ["Magenta", "#F435F6"], ["Rosa", "#D5B4DE"], ["Coral", "#FA6173"],
    ["Vermelho", "#F82D29"], ["Marrom", "#805003"], ["Laranja", "#F9903B"],
    ["Creme", "#FCEBD7"], ["Bege", "#D5C5A1"], ["Marrom claro", "#B17C38"],
    ["Cinza", "#8C8C89"], ["Cinza claro", "#BEBEBE"], ["Preto", "#1B1B1B"],
]
MATERIALS = ["PLA", "PETG", "PLA-CF", "PETG-CF", "ABS", "ASA", "SILK", "PET-CF",
             "PAHT-CF", "S-PAHT", "S-Multi", "PA-CF", "HIPS", "PVA", "TPU-90A",
             "TPU-95A", "TPU-64D", "PC", "PA", "PC-ABS", "PPS-CF"]

DEFAULTS = {
    "ip": "", "serial": "", "code": "",
    "map_mode": "auto",     # auto = dialogo do Orca + tabela | table = so a tabela
    "slot_mode": "real",    # real = material do slot como a impressora informa | free = qualquer
    "map_table": {},        # {"8": 4}  filamento (1..) -> slot (1..4)
    "leveling": True, "flow_cali": False, "timelapse": False,
}

API_ERRORS = {
    -2: "O modo LAN está desligado na impressora.",
    -1: "A impressora recusou os parâmetros do comando.",
    1: "Número de série ou check code não conferem com a impressora.",
    2: "A impressora está ocupada.",
    3: "O arquivo não existe na impressora.",
}


class C5Error(Exception):
    """Falha esperada (rede, credencial, arquivo). A mensagem vai para o usuário."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class Cancelled(Exception):
    pass


# --------------------------------------------------------------------------- #
# Configurações
# --------------------------------------------------------------------------- #

_store_dir = None


def storage_dir():
    """Pasta privada do plugin (dentro da pasta de dados do Orca)."""
    global _store_dir
    if _store_dir is None:
        _store_dir = orca.host.plugin.storage()
    return _store_dir


def load_settings():
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        with open(os.path.join(storage_dir(), "settings.json"), "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        if isinstance(saved, dict):
            cfg.update({k: v for k, v in saved.items() if k in DEFAULTS})
    except Exception:
        pass
    if not isinstance(cfg.get("map_table"), dict):
        cfg["map_table"] = {}
    return cfg


def save_settings(cfg):
    with open(os.path.join(storage_dir(), "settings.json"), "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)


def job_temp_grants(env, windows=None):
    """Pastas onde o Orca grava o 3MF do trabalho: <temp>/orcaslicer_model/*.

    Windows usa TMP/TEMP; macOS e Linux usam TMPDIR (ou /tmp). No macOS o
    TMPDIR fica em /var/folders/..., que é um atalho para /private/var/...,
    então declara as duas grafias. Só olha variáveis de ambiente: nada de
    tempfile.gettempdir(), que cria arquivos de teste e dispara avisos do Orca.
    """
    if windows is None:
        windows = os.name == "nt"
    names = ("TMP", "TEMP") if windows else ("TMPDIR", "TMP", "TEMP", "TEMPDIR")
    temp = next((env.get(n) for n in names if env.get(n)), None)
    if not temp and not windows:
        temp = "/tmp"
    if not temp:
        return []
    roots = [temp.rstrip("/\\")]
    for prefix in ("/var/", "/tmp"):
        if roots[0].startswith(prefix):
            roots.append("/private" + roots[0])
    sep = "\\" if "\\" in roots[0] else "/"
    return [root + sep + "orcaslicer_model" + sep + "*" for root in roots]


def clean_host(text):
    """'http://192.168.0.5:8898/x' -> '192.168.0.5'."""
    host = str(text or "").strip()
    if "://" in host:
        host = host.split("://", 1)[1]
    host = host.split("/", 1)[0]
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host


# --------------------------------------------------------------------------- #
# Cliente da API local (HTTP, porta 8898)
# --------------------------------------------------------------------------- #

class C5Client:
    def __init__(self, ip, serial, code):
        self.ip, self.serial, self.code = clean_host(ip), str(serial).strip(), str(code).strip()

    def ready(self):
        return bool(self.ip and self.serial and self.code)

    def _fail(self, exc):
        if isinstance(exc, PermissionError):
            return C5Error("O OrcaSlicer pediu permissão para o plugin acessar "
                           f"{self.ip}. Responda Sim no aviso e tente de novo.")
        if isinstance(exc, TimeoutError):
            return C5Error(f"A impressora em {self.ip} não respondeu (tempo esgotado).")
        return C5Error(f"Não consegui falar com {self.ip}: {exc}")

    def call(self, path, body=None, timeout=6):
        """POST JSON autenticado. Devolve o JSON; levanta C5Error se code != 0."""
        if not self.ready():
            raise C5Error("Preencha IP, número de série e check code na aba Creator 5.")
        payload = {"serialNumber": self.serial, "checkCode": self.code}
        payload.update(body or {})
        conn = http.client.HTTPConnection(self.ip, API_PORT, timeout=timeout)
        try:
            conn.request("POST", path, body=json.dumps(payload).encode("utf-8"),
                         headers={"Content-Type": "application/json", "Accept": "application/json"})
            raw = conn.getresponse().read()
        except (OSError, http.client.HTTPException) as exc:
            raise self._fail(exc)
        finally:
            conn.close()
        return self._parse(raw, path)

    @staticmethod
    def _parse(raw, path):
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            raise C5Error(f"Resposta inesperada da impressora em {path}.")
        code = data.get("code", 0) if isinstance(data, dict) else -1
        if code != 0:
            text = API_ERRORS.get(code) or str(data.get("message") or f"erro {code}")
            raise C5Error(text, code)
        return data

    def detail(self, timeout=6):
        data = self.call("/detail", timeout=timeout).get("detail")
        return data if isinstance(data, dict) else {}

    def control(self, cmd, args):
        """Atenção: a impressora responde Success até para comando que ignora."""
        return self.call("/control", {"payload": {"cmd": cmd, "args": args}})

    def files(self):
        return list(self.call("/gcodeList", timeout=15).get("gcodeList") or [])

    def thumb(self, name):
        return self.call("/gcodeThumb", {"fileName": name}, timeout=20).get("imageData") or ""

    def print_file(self, name, leveling, flow_cali, timelapse, mappings=None):
        return self.call("/printGcode", {
            "fileName": name, "levelingBeforePrint": bool(leveling),
            "flowCalibration": bool(flow_cali), "timeLapseVideo": bool(timelapse),
            "materialMappings": mappings or [],
        }, timeout=30)

    def upload(self, path, name, progress=None, cancel=None):
        """Envia o arquivo sem iniciar a impressão (printNow=false)."""
        if not self.ready():
            raise C5Error("Preencha IP, número de série e check code na aba Creator 5.")
        if cancel and cancel():
            raise Cancelled()
        size = os.path.getsize(path)
        boundary = "----creator5" + os.urandom(8).hex()
        head = (f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="gcodeFile"; filename="{name}"\r\n'
                "Content-Type: application/octet-stream\r\n\r\n").encode("utf-8")
        tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
        conn = http.client.HTTPConnection(self.ip, API_PORT, timeout=120)
        try:
            # http.client mantém a caixa dos nomes de cabeçalho, como o firmware espera.
            conn.putrequest("POST", "/uploadGcode", skip_accept_encoding=True)
            for key, value in (("serialNumber", self.serial), ("checkCode", self.code),
                               ("fileSize", str(size)), ("printNow", "false"),
                               ("levelingBeforePrint", "false"), ("flowCalibration", "false"),
                               ("timeLapseVideo", "false"),
                               ("Content-Type", f"multipart/form-data; boundary={boundary}"),
                               ("Content-Length", str(len(head) + size + len(tail))),
                               ("Accept", "application/json")):
                conn.putheader(key, value)
            conn.endheaders()
            conn.send(head)
            sent = 0
            with open(path, "rb") as fh:
                while True:
                    if cancel and cancel():
                        raise Cancelled()
                    chunk = fh.read(256 * 1024)
                    if not chunk:
                        break
                    conn.send(chunk)
                    sent += len(chunk)
                    if progress:
                        progress(sent, size)
            conn.send(tail)
            raw = conn.getresponse().read()
        except (OSError, http.client.HTTPException) as exc:
            raise self._fail(exc)
        finally:
            conn.close()
        return self._parse(raw, "/uploadGcode")


# --------------------------------------------------------------------------- #
# G-code: extrair do 3MF, achar ferramentas usadas, trocar T<n>
# --------------------------------------------------------------------------- #

_T_LINE = re.compile(rb"^(\s*)T(\d+)(\s*(?:;.*)?)$")      # troca de ferramenta
_M10X = re.compile(rb"^\s*M10[49]\b", re.I)               # temperatura por bico
_T_ARG = re.compile(rb"(?<=\s)T(\d+)\b")


def _code_part(line):
    return line.split(b";", 1)[0]


def open_gcode(path, plate_index=1):
    """Abre o G-code da placa: de dentro do .3mf do Orca ou do próprio arquivo."""
    if zipfile.is_zipfile(path):
        bundle = zipfile.ZipFile(path)
        names = [n for n in bundle.namelist()
                 if n.lower().startswith("metadata/") and n.lower().endswith(".gcode")]
        wanted = f"metadata/plate_{plate_index}.gcode"
        pick = next((n for n in names if n.lower() == wanted), None) or (sorted(names)[0] if names else None)
        if not pick:
            bundle.close()
            raise C5Error("O arquivo fatiado não contém G-code. Fatie a placa de novo.")
        return bundle.open(pick), bundle
    return open(path, "rb"), None


def scan_tools(path, plate_index=1):
    """Ferramentas selecionadas por linhas T<n>, na ordem em que aparecem."""
    used = []
    stream, bundle = open_gcode(path, plate_index)
    try:
        for line in stream:
            if line[:1] in b"T \t":
                m = _T_LINE.match(line.rstrip(b"\r\n"))
                if m:
                    tool = int(m.group(2))
                    if tool not in used:
                        used.append(tool)
    finally:
        stream.close()
        if bundle:
            bundle.close()
    return used or [0]      # G-code de um filamento só pode não ter nenhuma linha T


def rewrite_gcode(path, out_path, tool_map, plate_index=1):
    """Copia o G-code para out_path trocando ferramentas conforme tool_map {antiga: nova}.

    Linhas alteradas: ``T<n>`` e o parâmetro ``T<n>`` de M104/M109. M104/M109 de
    ferramenta fora do mapa fica como está quando o bico existe (0..3) e é
    comentado quando não existe na impressora.
    """
    changing = any(old != new for old, new in tool_map.items())
    changed = 0
    stream, bundle = open_gcode(path, plate_index)
    try:
        with open(out_path, "wb") as out:
            for line in stream:
                first = line[:1]
                if first in b"T \t":
                    body = line.rstrip(b"\r\n")
                    m = _T_LINE.match(body)
                    if m and int(m.group(2)) in tool_map:
                        new = tool_map[int(m.group(2))]
                        if new != int(m.group(2)):
                            line = m.group(1) + b"T%d" % new + m.group(3) + line[len(body):]
                            changed += 1
                if changing and first in b"Mm \t" and _M10X.match(line):
                    code = _code_part(line)
                    m = _T_ARG.search(code)
                    if m:
                        old = int(m.group(1))
                        if old in tool_map:
                            if tool_map[old] != old:
                                code = code[:m.start()] + b"T%d" % tool_map[old] + code[m.end():]
                                line = code + line[len(_code_part(line)):]
                                changed += 1
                        elif old >= TOOLS:        # bico que a impressora não tem
                            line = b"; [creator5] removido: " + line
                            changed += 1
                out.write(line)
            if changing:
                note = ", ".join(f"T{o}->T{n}" for o, n in sorted(tool_map.items()))
                out.write(f"\n; [creator5] ferramentas remapeadas: {note}\n".encode("ascii"))
    finally:
        stream.close()
        if bundle:
            bundle.close()
    return changed


def parse_dialog_mapping(ams_mapping):
    """ams_mapping do Orca: lista por filamento com o id da bandeja (0..3) ou -1.

    Devolve {filamento_0based: slot_1based} só com as entradas válidas."""
    try:
        items = json.loads(ams_mapping) if ams_mapping else []
    except ValueError:
        return {}
    result = {}
    if isinstance(items, list):
        for index, tray in enumerate(items):
            if isinstance(tray, int) and 0 <= tray < TOOLS:
                result[index] = tray + 1
    return result


def resolve_mapping(used, dialog, table, mode):
    """Decide o slot (1..4) de cada filamento usado. Devolve {filamento: slot}."""
    def from_table(tool):
        try:
            slot = int(table.get(str(tool + 1)) or 0)
        except (TypeError, ValueError):
            slot = 0
        return slot if 1 <= slot <= TOOLS else None

    order = (from_table, dialog.get) if mode == "table" else (dialog.get, from_table)
    result = {tool: order[0](tool) or order[1](tool) for tool in used}
    taken = {slot for slot in result.values() if slot}
    for tool in used:                       # sem escolha: filamento N -> slot N, se livre
        if result[tool] is None:
            if tool < TOOLS and (tool + 1) not in taken:
                result[tool] = tool + 1
                taken.add(tool + 1)
            else:
                raise C5Error(f"O filamento {tool + 1} não tem slot definido. Escolha o slot "
                              "no diálogo de impressão ou na tabela da aba Creator 5.")
    return result


def safe_name(text):
    """Nome do arquivo na impressora: ASCII simples, sempre .gcode."""
    stem = re.sub(r"\.(gcode\.3mf|3mf|gcode)$", "", str(text or "").strip(), flags=re.I)
    stem = re.sub(r"[^A-Za-z0-9._ -]+", "_", stem).strip(" ._")[:80]
    return (stem or "orca_job") + ".gcode"


# --------------------------------------------------------------------------- #
# Estado traduzido para o formato que o Orca espera do agente (estilo Bambu)
# --------------------------------------------------------------------------- #

STATE_MAP = {"ready": "IDLE", "completed": "FINISH", "cancel": "FAILED", "error": "FAILED",
             "pausing": "PAUSE", "paused": "PAUSE", "printing": "RUNNING", "heating": "RUNNING",
             "busy": "RUNNING", "calibrate_doing": "RUNNING"}


def orca_type(material):
    """Material do slot -> tipo de filamento do Orca (para o mapeamento automático)."""
    name = str(material or "").strip().upper()
    if name == "SILK":
        return "PLA"
    if name.startswith("TPU"):
        return "TPU"
    return name


def _num(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def slots_of(detail):
    info = (detail or {}).get("matlStationInfo") or {}
    by_id = {int(_num(s.get("slotId"))): s for s in info.get("slotInfos") or [] if isinstance(s, dict)}
    return [by_id.get(i, {"slotId": i}) for i in range(1, TOOLS + 1)]


def build_ams(detail, slot_mode):
    trays, bits = [], 0
    for index, slot in enumerate(slots_of(detail)):
        tray = {"id": str(index), "tag_uid": "0000000000000000", "tray_info_idx": ""}
        color = str(slot.get("materialColor") or "").lstrip("#").upper()
        if slot.get("hasFilament") or slot_mode == "free":
            bits |= 1 << index
            rgba = (color if re.fullmatch(r"[0-9A-F]{6}", color) else "BEBEBE") + "FF"
            # modo livre: sem tipo o Orca trata a bandeja como "desconhecida" e
            # deixa escolher qualquer filamento para ela.
            tray.update({"tray_type": "" if slot_mode == "free" else orca_type(slot.get("materialName")),
                         "tray_color": rgba, "cols": [rgba], "ctype": 1})
        else:
            tray.update({"tray_type": "", "tray_color": "00000000", "tray_slot_placeholder": "1"})
        trays.append(tray)
    return {"ams": [{"id": "0", "info": "0002", "tray": trays}],
            "ams_exist_bits": "1", "tray_exist_bits": "%X" % bits}


def build_push(detail, slot_mode):
    d = detail or {}
    state = STATE_MAP.get(str(d.get("status") or "").lower(), "IDLE")
    temps = d.get("nozzleTemps") or []
    targets = d.get("nozzleTargetTemps") or []
    active = int(_num((d.get("matlStationInfo") or {}).get("currentSlot"))) - 1
    if not 0 <= active < len(temps):
        active = max(range(len(targets)), key=lambda i: _num(targets[i])) if targets else 0
    name = str(d.get("printFileName") or "")
    push = {
        "command": "push_status", "msg": 0, "support_mqtt_alive": True,
        "gcode_state": state, "mc_print_stage": {"RUNNING": 1, "PAUSE": 2, "FINISH": 3}.get(state, 0),
        "mc_print_error_code": 0, "print_error": 0,
        "sdcard": True, "home_flag": 1 << 8,            # armazenamento interno presente
        "support_send_to_sd": True, "support_bed_leveling": 1,
        "nozzle_temp_range": [100, 320], "bed_temp_range": [0, 120],
        "nozzle_temper": _num(temps[active]) if active < len(temps) else 0,
        "nozzle_target_temper": _num(targets[active]) if active < len(targets) else 0,
        "bed_temper": _num(d.get("platTemp")), "bed_target_temper": _num(d.get("platTargetTemp")),
        "subtask_name": name, "gcode_file": name,
        "mc_percent": max(0, min(100, int(round(_num(d.get("printProgress")) * 100)))),
        "mc_remaining_time": int(_num(d.get("estimatedTime")) // 60),
        "layer_num": int(_num(d.get("printLayer"))), "total_layer_num": int(_num(d.get("targetPrintLayer"))),
        "ams": build_ams(d, slot_mode),
    }
    return json.dumps({"print": push, "t_utc": int(time.time() * 1000)})


# --------------------------------------------------------------------------- #
# Hub: um estado só, compartilhado pela aba e pelo agente
# --------------------------------------------------------------------------- #

class Hub:
    def __init__(self):
        self.lock = threading.RLock()
        self.cfg = None
        self.detail = None
        self.online = False
        self.error = ""
        self.page = None            # C5Page com a aba aberta
        self.agent = None           # C5Agent quando o Orca o ativou
        self.page_seen = 0.0
        self.last_job = None
        self.thread = None
        self.threaded = True
        self.stopping = False
        self.wake = threading.Event()
        self.tasks = []
        self.fast_polls = 0

    # -- configuração ------------------------------------------------------- #

    def settings(self):
        with self.lock:
            if self.cfg is None:
                self.cfg = load_settings()
            return self.cfg

    def client(self):
        cfg = self.settings()
        return C5Client(cfg["ip"], cfg["serial"], cfg["code"])

    def update_settings(self, changes):
        with self.lock:
            cfg = self.settings()
            cfg.update(changes)
            try:
                save_settings(cfg)
            except Exception as exc:
                self.toast("error", f"Não consegui salvar as configurações: {exc}")

    # -- laço de leitura ---------------------------------------------------- #

    def start(self):
        """Garante a thread de leitura. Sem permissão de thread, a aba pede leituras."""
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                self.wake.set()
                return True
            self.stopping = False
            try:
                self.thread = threading.Thread(target=self._loop, name="creator5-poll", daemon=True)
                self.thread.start()
                self.threaded = True
            except Exception:
                self.thread = None
                self.threaded = False
            return self.threaded

    def stop(self):
        self.stopping = True
        self.wake.set()

    def _interval(self):
        if self.fast_polls > 0:
            self.fast_polls -= 1
            return 1.5
        page_open = time.time() - self.page_seen < 20
        printing = STATE_MAP.get(str((self.detail or {}).get("status") or "").lower()) in ("RUNNING", "PAUSE")
        if page_open or printing:
            return 2.5
        if self.agent is not None and self.agent.live:
            return 6.0
        return None                 # ninguém olhando: dorme até ser acordado

    def _loop(self):
        while not self.stopping:
            self.step()
            self.wake.wait(self._interval())
            self.wake.clear()

    def step(self):
        """Executa comandos pendentes, lê /detail e avisa aba e agente."""
        with self.lock:
            tasks, self.tasks = self.tasks, []
        for task in tasks:
            try:
                task()
            except C5Error as exc:
                self.toast("error", str(exc))
            except Exception as exc:                    # noqa: BLE001
                self.toast("error", f"Erro inesperado: {exc}")
        client = self.client()
        if client.ready():
            try:
                detail = client.detail()
                self.detail, self.online, self.error = detail, True, ""
            except C5Error as exc:
                self.online, self.error = False, str(exc)
        else:
            self.online, self.error = False, ""
        self.publish()

    def submit(self, task):
        """Roda `task` fora da thread da interface (ou na hora, sem thread)."""
        with self.lock:
            self.tasks.append(task)
            self.fast_polls = 3
        if not self.start():
            self.step()

    # -- saída -------------------------------------------------------------- #

    def state(self):
        cfg = self.settings()
        agent = self.agent
        return {
            "type": "state", "version": VERSION, "online": self.online, "error": self.error,
            "detail": self.detail if self.online else None, "threaded": self.threaded,
            "cfg": {"ip": cfg["ip"], "serial": cfg["serial"], "has_code": bool(cfg["code"]),
                    "map_mode": cfg["map_mode"], "slot_mode": cfg["slot_mode"],
                    "map_table": cfg["map_table"], "leveling": cfg["leveling"],
                    "flow_cali": cfg["flow_cali"], "timelapse": cfg["timelapse"]},
            "agent": {"live": bool(agent and agent.live), "dev_id": agent.dev_id if agent else ""},
            "last_job": self.last_job, "palette": PALETTE, "materials": MATERIALS,
            "max_filaments": MAX_FILAMENTS, "cam_port": CAM_PORT,
        }

    def post(self, message):
        page = self.page
        if page is not None:
            try:
                page.post_message(message)
            except Exception:
                pass

    def toast(self, level, text):
        self.post({"type": "toast", "level": level, "text": text})

    def publish(self):
        self.post(self.state())
        agent = self.agent
        if agent is not None and agent.live and self.online:
            agent.push_status()

    # -- envio de trabalho (agente) ----------------------------------------- #

    def send_job(self, path, plate_index, project_name, dialog_mapping, start, options,
                 update=None, cancel=None):
        """Extrai, remapeia, envia e (se start) inicia. Devolve o resumo do envio."""
        cfg = self.settings()
        client = self.client()
        try:
            used = scan_tools(path, plate_index)
        except PermissionError:
            raise C5Error("O OrcaSlicer pediu permissão para o plugin ler o arquivo fatiado. "
                          "Responda Sim no aviso e envie de novo.")
        slots = resolve_mapping(used, dialog_mapping, cfg["map_table"], cfg["map_mode"])
        tool_map = {tool: slot - 1 for tool, slot in slots.items()}
        staged = os.path.join(storage_dir(), "job.gcode")
        changed = rewrite_gcode(path, staged, tool_map, plate_index)
        name = safe_name(project_name)
        summary = {"file": name, "start": start, "changed": changed, "when": time.strftime("%d/%m %H:%M"),
                   "mapping": [{"filament": t + 1, "slot": s} for t, s in sorted(slots.items())]}
        try:
            if update:
                update(1, 0, "0%")

            def progress(sent, total):
                if update and total:
                    pct = int(sent * 100 / total)
                    update(1, max(1, min(100, pct)), f"{pct}%")

            try:
                client.upload(staged, name, progress, cancel)
            except C5Error as exc:
                if exc.code != 2:
                    raise
                # Impressão anterior concluída deixa a impressora "ocupada" até liberar a mesa.
                client.control("stateCtrl_cmd", {"action": "setClearPlatform"})
                time.sleep(2.0)
                client.upload(staged, name, progress, cancel)
            if start:
                if update:
                    update(3, 0, "")
                info = slots_of(self.detail)
                mappings = [{"toolId": slot - 1, "slotId": slot,
                             "materialName": str(info[slot - 1].get("materialName") or "PLA"),
                             "toolMaterialColor": str(info[slot - 1].get("materialColor") or "#FFFFFF"),
                             "slotMaterialColor": str(info[slot - 1].get("materialColor") or "#FFFFFF")}
                            for slot in sorted(set(slots.values()))]
                client.print_file(name, options.get("leveling"), options.get("flow_cali"),
                                  options.get("timelapse"), mappings)
        finally:
            try:
                os.remove(staged)
            except OSError:
                pass
        summary["ok"] = True
        self.last_job = summary
        self.fast_polls = 3
        self.wake.set()
        return summary

    # -- mensagens da aba --------------------------------------------------- #

    def handle(self, msg):
        kind = msg.get("type")
        if kind in ("ready", "ping"):
            self.page_seen = time.time()
            if kind == "ready":
                self.post(self.state())
            if self.client().ready() and not self.start():
                self.step()
        elif kind == "connect":
            self.connect(msg)
        elif kind == "set":
            allowed = {"map_mode": ("auto", "table"), "slot_mode": ("real", "free")}
            changes = {}
            for key, value in (msg.get("values") or {}).items():
                if key in allowed and value in allowed[key]:
                    changes[key] = value
                elif key in ("leveling", "flow_cali", "timelapse"):
                    changes[key] = bool(value)
                elif key == "map_table" and isinstance(value, dict):
                    changes[key] = {str(k): int(v) for k, v in value.items()
                                    if str(k).isdigit() and str(v).isdigit() and 1 <= int(v) <= TOOLS}
            self.update_settings(changes)
            self.publish()
        elif kind == "cmd":
            self.submit(lambda: self.command(msg))
        elif kind == "files":
            self.submit(lambda: self.post({"type": "files", "list": self.client().files()}))
        elif kind == "thumb":
            name = str(msg.get("name") or "")
            self.submit(lambda: self.post({"type": "thumb", "name": name, "data": self.client().thumb(name)}))
        elif kind == "print":
            name = str(msg.get("name") or "")
            cfg = self.settings()

            def run():
                self.client().print_file(name, cfg["leveling"], cfg["flow_cali"], cfg["timelapse"])
                self.toast("ok", f"Impressão de {name} iniciada.")
            self.submit(run)

    def connect(self, msg):
        """Salva e testa já, na thread da interface: é aqui que o Orca mostra o
        pedido de permissão de rede e a resposta vale na hora."""
        changes = {"ip": clean_host(msg.get("ip")), "serial": str(msg.get("serial") or "").strip()}
        if str(msg.get("code") or "").strip():
            changes["code"] = str(msg.get("code")).strip()
        self.update_settings(changes)
        try:
            self.detail = self.client().detail(timeout=4)
            self.online, self.error = True, ""
            self.toast("ok", "Conectado à impressora.")
        except C5Error as exc:
            self.online, self.error = False, str(exc)
            self.toast("error", str(exc))
        self.fast_polls = 2
        self.start()
        self.publish()

    def command(self, msg):
        """Comandos de /control vindos da aba. O laço relê /detail logo depois."""
        name, value, client = msg.get("name"), msg.get("value"), self.client()
        printer = {"zAxisCompensation": -200.0, "speed": -200, "chamberFan": -200, "coolingFan": -200}
        if name == "light":
            client.control("lightControl_cmd", {"status": "open" if value else "close"})
        elif name == "job" and value in ("pause", "continue", "cancel"):
            client.control("jobCtl_cmd", {"jobID": "", "action": value})
        elif name == "clear":
            client.control("stateCtrl_cmd", {"action": "setClearPlatform"})
        elif name == "nozzle":
            nozzles = [-200] * TOOLS
            nozzles[int(msg.get("index", 0)) % TOOLS] = max(0, int(_num(value)))
            client.control("temperatureCtl_cmd", {"platform": -200, "chamber": -200, "nozzles": nozzles})
        elif name in ("bed", "chamber"):
            target = int(_num(value))
            args = {"platform": -200, "chamber": -200, "nozzles": [-200] * TOOLS}
            args["platform" if name == "bed" else "chamber"] = target if target > 0 else -100
            client.control("temperatureCtl_cmd", args)
        elif name == "speed":
            printer["speed"] = max(10, min(300, int(_num(value, 100))))
            client.control("printerCtl_cmd", printer)
        elif name in ("coolingFan", "chamberFan"):
            printer[name] = max(0, min(255, int(round(_num(value) * 2.55))))
            client.control("printerCtl_cmd", printer)
        elif name == "zoffset":
            printer["zAxisCompensation"] = round(_num(value), 3)
            client.control("printerCtl_cmd", printer)
        elif name == "slot":
            client.control("msConfig_cmd", {"slot": int(_num(msg.get("slot"), 1)),
                                            "mt": str(msg.get("material") or "PLA"),
                                            "rgb": str(msg.get("color") or "#FFFFFF")})
        elif name == "shutdown":
            minutes = max(0, int(_num(value)))
            client.control("delayClose_cmd", {"automaticShutdown": "open" if minutes else "close",
                                              "shutdownAfterTime": minutes})
        elif name == "rename" and str(value or "").strip():
            client.control("reName_cmd", {"name": str(value).strip()[:32]})
        elif name == "camera":
            # Dependendo do firmware a câmera já fica ligada; o comando é inofensivo.
            for cmd in ("streamCtrl_cmd", "streamCtrl"):
                client.control(cmd, {"action": "open" if value else "close"})


HUB = Hub()


# --------------------------------------------------------------------------- #
# Aba "Creator 5"
# --------------------------------------------------------------------------- #

class C5Page(orca.pages.PagesPluginCapabilityBase):
    def get_name(self):
        return "Creator 5"

    def get_ui(self):
        return PAGE_HTML

    def on_message(self, data):
        HUB.page = self
        try:
            if isinstance(data, str):
                data = json.loads(data)
            if isinstance(data, dict):
                HUB.handle(data)
        except Exception as exc:                        # noqa: BLE001
            HUB.toast("error", f"Erro no plugin: {exc}")

    def on_unload(self):
        HUB.page = None
        if HUB.agent is None:
            HUB.stop()


# --------------------------------------------------------------------------- #
# Agente de impressora (botões Imprimir / Enviar do Orca)
# --------------------------------------------------------------------------- #

pa = orca.printer_agent
STAGE_CREATE, STAGE_FINISHED, STAGE_ERROR = 0, 6, 7
ERR_CANCELED = -18             # BAMBU_NETWORK_ERR_CANCELED


class C5Agent(pa.PrinterAgentBase):
    def __init__(self):
        super().__init__()
        self.callbacks = {}
        self.selected = ""
        self.dev_id = ""
        self.live = False

    def get_name(self):
        return "Creator 5 (agente)"

    def get_agent_info(self):
        return pa.AgentInfo(AGENT_ID, "FlashForge Creator 5 (plugin)", VERSION,
                            "Envio pela API local da Creator 5 com mapeamento de slots")

    # -- callbacks do host (podem ser None) --------------------------------- #

    def _store(self, key, fn):
        self.callbacks[key] = fn
        return 0

    def set_on_ssdp_msg_fn(self, fn): return self._store("ssdp", fn)
    def set_on_local_connect_fn(self, fn): return self._store("local_connect", fn)
    def set_on_local_message_fn(self, fn): return self._store("local_message", fn)
    def set_on_message_fn(self, fn): return self._store("message", fn)
    def set_on_user_message_fn(self, fn): return self._store("user_message", fn)
    def set_on_printer_connected_fn(self, fn): return self._store("printer_connected", fn)
    def set_on_subscribe_failure_fn(self, fn): return self._store("subscribe_failure", fn)
    def set_server_callback(self, fn): return self._store("server_error", fn)
    def set_queue_on_main_fn(self, fn): return self._store("queue_on_main", fn)

    def _emit(self, key, *args):
        fn = self.callbacks.get(key)
        if fn is not None:
            try:
                fn(*args)
            except Exception:
                pass

    # -- descoberta, seleção, conexão --------------------------------------- #

    def start_discovery(self, start, sending):
        # Só anuncia depois que o Orca informou o id que ele usa para a impressora.
        ip = HUB.settings()["ip"]
        if start and ip and self.dev_id:
            pro = "pro" in str((HUB.detail or {}).get("model") or "").lower()
            self._emit("ssdp", json.dumps({
                "dev_id": self.dev_id, "dev_name": "Creator 5", "dev_ip": ip,
                "dev_type": "Flashforge-Creator-5-Pro" if pro else "Flashforge-Creator-5",
                "dev_signal": "0", "connect_type": "lan", "bind_state": "free",
                "sec_link": "secure", "ssdp_version": "v1"}))
        return True

    def get_user_selected_machine(self):
        return self.selected

    def set_user_selected_machine(self, dev_id):
        self.selected = dev_id
        return 0

    def connect_printer(self, params):
        # Chamado na thread da interface: nada de rede aqui.
        self.dev_id = params.dev_id
        self.live = True
        HUB.agent = self
        if not HUB.settings()["ip"] and params.host:
            HUB.update_settings({"ip": clean_host(params.host)})
        HUB.start()
        self._emit("local_connect", 0, self.dev_id, "0")
        return 0

    def disconnect_printer(self):
        self.live = False
        return 0

    def on_unload(self):
        self.live = False
        HUB.agent = None
        if HUB.page is None:
            HUB.stop()

    def push_status(self):
        if self.live and self.dev_id:
            self._emit("local_message", self.dev_id, build_push(HUB.detail, HUB.settings()["slot_mode"]))

    def send_message(self, dev_id, json_str, qos, flag):
        return -7010

    def send_message_to_printer(self, dev_id, json_str, qos, flag):
        """Comandos em JSON estilo Bambu que o Orca manda para a impressora."""
        try:
            msg = json.loads(json_str)
        except ValueError:
            return -1
        info, pushing, job = msg.get("info") or {}, msg.get("pushing") or {}, msg.get("print") or {}
        if info.get("command") == "get_version":
            firmware = str((HUB.detail or {}).get("firmwareVersion") or "1.0.0")
            self._emit("local_message", dev_id, json.dumps({"info": {
                "command": "get_version", "sequence_id": str(info.get("sequence_id", "0")),
                "module": [{"name": "ota", "sw_ver": firmware, "hw_ver": "",
                            "sn": HUB.settings()["serial"]}]}}))
            return 0
        if pushing.get("command") == "pushall":
            if HUB.online:
                self.push_status()
            HUB.start()
            return 0
        action = {"pause": "pause", "resume": "continue", "stop": "cancel"}.get(job.get("command"))
        if action:
            HUB.submit(lambda: HUB.command({"name": "job", "value": action}))
            return 0
        return -7010

    # -- trabalhos ----------------------------------------------------------- #

    def _job(self, params, update_fn, cancel_fn, start):
        def update(stage, code, text):
            if update_fn is not None:
                try:
                    update_fn(stage, code, text)
                except Exception:
                    pass
        try:
            update(STAGE_CREATE, 0, "")
            HUB.send_job(
                params.filename, int(params.plate_index or 1),
                params.project_name or params.task_name or os.path.basename(params.filename),
                parse_dialog_mapping(params.ams_mapping), start,
                {"leveling": params.task_bed_leveling, "flow_cali": params.task_flow_cali,
                 "timelapse": params.task_record_timelapse},
                update, cancel_fn)
            update(STAGE_FINISHED, 100, "1")
            return 0
        except Cancelled:
            return ERR_CANCELED
        except Exception as exc:                        # noqa: BLE001
            text = str(exc) if isinstance(exc, C5Error) else f"Erro no plugin Creator 5: {exc}"
            HUB.last_job = {"ok": False, "error": text, "when": time.strftime("%d/%m %H:%M")}
            HUB.toast("error", text)
            update(STAGE_ERROR, -1, text)
            return -1

    def start_send_gcode_to_sdcard(self, params, update_fn, cancel_fn, wait_fn):
        if params.project_name == "verify_job":     # só confere o acesso; nada a enviar
            return 0 if HUB.client().ready() else -1
        return self._job(params, update_fn, cancel_fn, False)

    def start_local_print(self, params, update_fn, cancel_fn):
        return self._job(params, update_fn, cancel_fn, True)

    def start_local_print_with_record(self, params, update_fn, cancel_fn, wait_fn):
        return self._job(params, update_fn, cancel_fn, True)

    def start_print(self, params, update_fn, cancel_fn, wait_fn):
        return -7010

    def start_sdcard_print(self, params, update_fn, cancel_fn):
        return -7010

    # -- vínculo / certificados: não se aplicam ----------------------------- #

    def bind_detect(self, dev_ip, sec_link, detect):
        detect.dev_id = clean_host(dev_ip)
        detect.dev_name = "Creator 5"
        detect.connect_type = "lan"
        detect.bind_state = "free"
        return 0

    def check_cert(self): return 0
    def ping_bind(self, ping_code): return 0
    def bind(self, dev_ip, dev_id, dev_model, sec_link, timezone, improved, update_fn): return 0
    def unbind(self, dev_id): return 0
    def request_bind_ticket(self): return (0, "")


# --------------------------------------------------------------------------- #
# Página (HTML + JS)
# --------------------------------------------------------------------------- #

PAGE_HTML = r"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<style>
  :root { --ok:#1f9d55; --warn:#c77700; --bad:#d64545; }
  * { box-sizing:border-box; }
  body { margin:0; padding:16px 20px 40px; font:14px/1.45 var(--orca-font, "Segoe UI", sans-serif);
         background:var(--orca-bg,#fff); color:var(--orca-fg,#222); }
  h1 { font-size:20px; margin:0; } h2 { font-size:15px; margin:0 0 10px; }
  .muted { color:var(--orca-muted,#777); } .small { font-size:12px; }
  .top { display:flex; align-items:center; gap:12px; flex-wrap:wrap; margin-bottom:14px; }
  .pill { padding:3px 10px; border-radius:999px; font-size:12px; font-weight:600; color:#fff; background:#888; }
  .pill.ok { background:var(--ok); } .pill.run { background:var(--orca-accent,#009688); }
  .pill.warn { background:var(--warn); } .pill.bad { background:var(--bad); }
  .grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(360px,1fr)); gap:14px; align-items:start; }
  .card { border:1px solid var(--orca-border,#ddd); border-radius:8px; padding:14px; }
  .row { display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin:6px 0; }
  .row > label { min-width:118px; } .grow { flex:1; }
  input, select, button { font:inherit; padding:5px 8px; border-radius:6px; border:1px solid var(--orca-border,#ccc);
         background:var(--orca-bg,#fff); color:inherit; }
  input[type=number] { width:76px; } input[type=text], input[type=password] { width:170px; }
  button { cursor:pointer; } button:disabled { opacity:.45; cursor:default; }
  button.primary { background:var(--orca-accent,#009688); color:var(--orca-accent-fg,#fff); border-color:transparent; }
  button.danger { color:var(--bad); }
  table { border-collapse:collapse; width:100%; } td, th { padding:4px 6px; text-align:left; }
  th { font-weight:600; font-size:12px; color:var(--orca-muted,#777); }
  .bar { height:10px; border-radius:6px; background:var(--orca-border,#ddd); overflow:hidden; }
  .bar > div { height:100%; width:0; background:var(--orca-accent,#009688); }
  .slots { display:grid; grid-template-columns:repeat(4,1fr); gap:8px; }
  .slot { border:1px solid var(--orca-border,#ddd); border-radius:8px; padding:8px; text-align:center; cursor:pointer; }
  .slot.active { outline:2px solid var(--orca-accent,#009688); } .slot.empty { opacity:.55; }
  .sw { width:34px; height:34px; border-radius:50%; margin:0 auto 4px; border:1px solid var(--orca-border,#999); }
  .pal { display:grid; grid-template-columns:repeat(12,1fr); gap:4px; margin:8px 0; }
  .pal div { aspect-ratio:1; border-radius:4px; border:1px solid var(--orca-border,#999); cursor:pointer; }
  .pal div.sel { outline:2px solid var(--orca-fg,#000); outline-offset:1px; }
  .map { display:grid; grid-template-columns:repeat(4,1fr); gap:6px; }
  .map label { display:flex; flex-direction:column; font-size:12px; gap:2px; } .map select { padding:3px; }
  #files { max-height:260px; overflow:auto; } #cam { width:100%; border-radius:6px; display:none; background:#000; }
  #thumb { max-width:160px; border-radius:6px; display:none; margin-top:8px; }
  #toast { position:fixed; right:16px; bottom:16px; max-width:420px; padding:10px 14px; border-radius:8px; color:#fff;
           background:#333; display:none; z-index:9; } #toast.error { background:var(--bad); } #toast.ok { background:var(--ok); }
  ol { margin:6px 0 0; padding-left:20px; } li { margin:3px 0; } .hide { display:none !important; }
</style></head><body>
<div class="top">
  <h1 id="title">Creator 5</h1><span id="pill" class="pill">—</span>
  <span id="sub" class="muted small"></span><span class="grow"></span>
  <span id="err" class="small" style="color:var(--bad)"></span>
</div>
<div class="grid">

<div class="card" id="c-conn">
  <h2>Conexão</h2>
  <div class="row"><label>IP da impressora</label><input id="ip" type="text" placeholder="192.168.0.50"></div>
  <div class="row"><label>Número de série</label><input id="serial" type="text"></div>
  <div class="row"><label>Check code</label><input id="code" type="password" autocomplete="off"></div>
  <div class="row"><button class="primary" id="b-conn">Salvar e conectar</button>
    <span class="muted small">Na tela da impressora, ligue o modo LAN e anote o check code.</span></div>
</div>

<div class="card" id="c-job">
  <h2>Impressão</h2>
  <div id="jfile" class="muted">Nenhum trabalho em andamento.</div>
  <div class="bar" style="margin:8px 0"><div id="jbar"></div></div>
  <div class="row small"><span id="jpct"></span><span id="jlayer" class="muted"></span><span class="grow"></span>
    <span id="jtime" class="muted"></span></div>
  <div class="row"><button id="b-pause">Pausar</button><button id="b-resume">Continuar</button>
    <button id="b-cancel" class="danger">Cancelar</button><button id="b-clear">Liberar mesa</button></div>
</div>

<div class="card" id="c-temp">
  <h2>Temperaturas</h2>
  <table><thead><tr><th></th><th>Atual</th><th>Alvo</th><th>Definir (°C)</th></tr></thead><tbody id="temps"></tbody></table>
</div>

<div class="card" id="c-slots">
  <h2>Slots de filamento</h2>
  <div class="slots" id="slots"></div>
  <div id="sloted" class="hide">
    <div class="row" style="margin-top:10px"><b id="se-title"></b><span class="grow"></span>
      <select id="se-mat"></select></div>
    <div class="pal" id="se-pal"></div>
    <div class="row"><button class="primary" id="se-ok">Aplicar</button><button id="se-no">Fechar</button>
      <span class="muted small">Altera só o material/cor registrados na impressora.</span></div>
  </div>
</div>

<div class="card" id="c-ctl">
  <h2>Controles</h2>
  <div class="row"><label>Luz</label><button id="b-light">—</button></div>
  <div class="row"><label>Velocidade</label><input id="speed" type="number" min="10" max="300" step="5"> %
    <button data-set="speed">Definir</button><span id="speed-now" class="muted small"></span></div>
  <div class="row"><label>Ventoinha da peça</label><input id="coolingFan" type="number" min="0" max="100" step="5"> %
    <button data-set="coolingFan">Definir</button><span id="coolingFan-now" class="muted small"></span></div>
  <div class="row"><label>Ventoinha da câmara</label><input id="chamberFan" type="number" min="0" max="100" step="5"> %
    <button data-set="chamberFan">Definir</button><span id="chamberFan-now" class="muted small"></span></div>
  <div class="row"><label>Offset Z</label><b id="z-now">—</b>
    <button data-z="-0.05">−0,05</button><button data-z="-0.01">−0,01</button>
    <button data-z="0.01">+0,01</button><button data-z="0.05">+0,05</button></div>
  <div class="row"><label>Desligar após imprimir</label><input id="shutdown" type="number" min="0" max="720" step="5"> min
    <button data-set="shutdown">Definir</button><span id="shutdown-now" class="muted small"></span></div>
  <div class="row"><label>Nome da impressora</label><input id="rename" type="text" maxlength="32">
    <button data-set="rename">Renomear</button></div>
</div>

<div class="card" id="c-cam">
  <h2>Câmera</h2>
  <div class="row"><button id="b-cam">Ligar câmera</button></div>
  <img id="cam" alt="câmera">
</div>

<div class="card" id="c-files">
  <h2>Arquivos na impressora</h2>
  <div class="row"><button id="b-files">Atualizar lista</button>
    <label style="min-width:0"><input type="checkbox" id="o-leveling"> Nivelar antes</label>
    <label style="min-width:0"><input type="checkbox" id="o-flow_cali"> Calibrar fluxo</label>
    <label style="min-width:0"><input type="checkbox" id="o-timelapse"> Timelapse</label></div>
  <div id="files" class="small muted">Clique em Atualizar lista.</div>
  <img id="thumb" alt="prévia">
</div>

<div class="card" id="c-map" style="grid-column:1/-1">
  <h2>Mapeamento de filamentos (Orca → slot da Creator 5)</h2>
  <div class="row"><label>Quem decide</label>
    <select id="map_mode">
      <option value="auto">O diálogo de impressão do Orca; a tabela abaixo cobre o que faltar</option>
      <option value="table">Sempre a tabela abaixo</option></select></div>
  <div class="row"><label>Slots no diálogo</label>
    <select id="slot_mode">
      <option value="real">Material real do slot (o Orca só deixa mapear material igual)</option>
      <option value="free">Livre: qualquer filamento em qualquer slot</option></select></div>
  <div class="map" id="map"></div>
  <p class="muted small">"Auto" = filamento N vai para o slot N quando N for de 1 a 4. Exemplo: marque Filamento 8 → Slot 4
    para que o que o Orca chama de filamento 8 saia pela cabeça 4. No envio o plugin troca os números de ferramenta
    no G-code (T7 vira T3).</p>
  <div id="lastjob" class="small"></div>
</div>

<div class="card" id="c-help" style="grid-column:1/-1">
  <h2>Botão Imprimir do Orca <span id="agent" class="pill">agente inativo</span></h2>
  <ol class="small">
    <li>No preset da impressora, informe o IP dela como host (botão de conexão ao lado do nome da impressora).</li>
    <li>Preferências → Desenvolvedor → Recursos experimentais → marque “Use printer agents instead of print hosts”.</li>
    <li>Configurações da impressora → Informações básicas → Avançado → Printer Agent → “FlashForge Creator 5 (plugin)”.</li>
    <li>Fatie e clique em Imprimir: o diálogo mostra os 4 slots; clique num filamento para escolher o slot.</li>
  </ol>
  <div class="muted small" id="ver"></div>
</div>
</div>
<div id="toast"></div>

<script>
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var S = null, slotEdit = null, palSel = null, camOn = false, built = false;
  function send(type, extra) { var m = { type: type }; for (var k in (extra || {})) m[k] = extra[k]; window.orca.postMessage(m); }
  function cmd(name, value, extra) { var m = { name: name, value: value }; for (var k in (extra || {})) m[k] = extra[k]; send('cmd', m); }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  function num(v) { v = parseFloat(v); return isFinite(v) ? v : 0; }
  function dur(s) { s = Math.max(0, Math.round(num(s))); var h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60); return h ? h + 'h ' + m + 'min' : m + 'min'; }
  function setv(el, v) { if (document.activeElement !== el && !el.dataset.dirty) el.value = v; }
  function toast(level, text) { var t = $('toast'); t.className = level; t.textContent = text; t.style.display = 'block';
    clearTimeout(toast.h); toast.h = setTimeout(function () { t.style.display = 'none'; }, level === 'error' ? 9000 : 3500); }

  var STATUS = { ready: ['Pronta', 'ok'], busy: ['Ocupada', 'warn'], printing: ['Imprimindo', 'run'], heating: ['Aquecendo', 'run'],
    pausing: ['Pausando', 'warn'], paused: ['Pausada', 'warn'], completed: ['Concluída', 'ok'], cancel: ['Cancelada', 'warn'],
    error: ['Erro', 'bad'], calibrate_doing: ['Calibrando', 'run'] };

  function build() {
    built = true;
    var h = '';
    for (var i = 1; i <= S.max_filaments; i++) {
      h += '<label>Filamento ' + i + '<select data-f="' + i + '"><option value="0">Auto</option>';
      for (var s = 1; s <= 4; s++) h += '<option value="' + s + '">Slot ' + s + '</option>';
      h += '</select></label>';
    }
    $('map').innerHTML = h;
    $('se-mat').innerHTML = S.materials.map(function (m) { return '<option>' + esc(m) + '</option>'; }).join('');
    $('se-pal').innerHTML = S.palette.map(function (p) { return '<div title="' + esc(p[0]) + '" data-c="' + p[1] + '" style="background:' + p[1] + '"></div>'; }).join('');
    var rows = '';
    for (var n = 0; n < 6; n++) {
      var label = n < 4 ? 'Bico ' + (n + 1) : (n === 4 ? 'Mesa' : 'Câmara');
      rows += '<tr id="t' + n + '"><td>' + label + '</td><td class="cur">—</td><td class="tgt">—</td><td><input type="number" min="0" max="320" step="5">' +
        ' <button data-t="' + n + '">Definir</button> <button data-t="' + n + '" data-off="1">Desligar</button></td></tr>';
    }
    $('temps').innerHTML = rows;
  }

  function render() {
    if (!built) build();
    var d = S.detail || {}, on = S.online, c = S.cfg;
    var st = STATUS[String(d.status || '').toLowerCase()] || [d.status || '—', ''];
    $('pill').textContent = on ? st[0] : 'Offline'; $('pill').className = 'pill ' + (on ? st[1] : 'bad');
    $('title').textContent = d.name || 'Creator 5';
    $('sub').textContent = on ? [d.model, d.firmwareVersion && ('firmware ' + d.firmwareVersion), c.ip].filter(Boolean).join(' · ') : '';
    $('err').textContent = S.error || '';
    setv($('ip'), c.ip); setv($('serial'), c.serial);
    $('code').placeholder = c.has_code ? '•••••• (salvo)' : '';
    ['c-job', 'c-temp', 'c-slots', 'c-ctl', 'c-cam', 'c-files'].forEach(function (id) { $(id).style.opacity = on ? 1 : .45; });

    // impressão
    var state = String(d.status || '').toLowerCase(), active = ['printing', 'heating', 'pausing', 'paused', 'busy', 'calibrate_doing'].indexOf(state) >= 0;
    var pct = Math.round(num(d.printProgress) * 100);
    $('jfile').textContent = (active || state === 'completed') && d.printFileName ? d.printFileName : 'Nenhum trabalho em andamento.';
    $('jbar').style.width = (active || state === 'completed' ? pct : 0) + '%';
    $('jpct').textContent = active ? pct + '%' : '';
    $('jlayer').textContent = active && num(d.targetPrintLayer) ? 'camada ' + num(d.printLayer) + ' de ' + num(d.targetPrintLayer) : '';
    $('jtime').textContent = active ? 'decorrido ' + dur(d.printDuration) + ' · restam ' + dur(d.estimatedTime) : '';
    $('b-pause').disabled = !(on && (state === 'printing' || state === 'heating'));
    $('b-resume').disabled = !(on && (state === 'paused' || state === 'pausing'));
    $('b-cancel').disabled = !(on && active);
    $('b-clear').disabled = !(on && (state === 'completed' || state === 'cancel'));

    // temperaturas
    var nt = d.nozzleTemps || [], ng = d.nozzleTargetTemps || [];
    var vals = [0, 1, 2, 3].map(function (i) { return [nt[i], ng[i]]; }).concat([[d.platTemp, d.platTargetTemp], [d.chamberTemp, d.chamberTargetTemp]]);
    vals.forEach(function (v, i) {
      var tr = $('t' + i);
      tr.querySelector('.cur').textContent = on && v[0] != null ? Math.round(num(v[0])) + ' °C' : '—';
      tr.querySelector('.tgt').textContent = on && num(v[1]) > 0 ? Math.round(num(v[1])) + ' °C' : '—';
    });
    $('t5').className = on && num(d.chamberTemp) > -100 ? '' : 'hide';   // só a Pro tem câmara aquecida

    // slots
    var info = d.matlStationInfo || {}, list = info.slotInfos || [], html = '';
    for (var s = 1; s <= 4; s++) {
      var sl = list.filter(function (x) { return x.slotId === s; })[0] || {};
      html += '<div class="slot' + (info.currentSlot === s ? ' active' : '') + (sl.hasFilament ? '' : ' empty') + '" data-slot="' + s + '">' +
        '<div class="sw" style="background:' + esc(sl.materialColor || 'transparent') + '"></div><b>Slot ' + s + '</b><br>' +
        '<span class="small">' + esc(sl.hasFilament ? (sl.materialName || '?') : 'vazio') + '</span></div>';
    }
    $('slots').innerHTML = html;

    // controles
    $('b-light').textContent = d.lightStatus === 'open' ? 'Desligar luz' : 'Ligar luz';
    $('speed-now').textContent = on && d.printSpeedAdjust != null ? 'atual: ' + d.printSpeedAdjust + ' %' : '';
    $('coolingFan-now').textContent = on && d.coolingFanSpeed != null ? 'leitura: ' + d.coolingFanSpeed : '';
    $('chamberFan-now').textContent = on && d.chamberFanSpeed != null ? 'leitura: ' + d.chamberFanSpeed : '';
    $('z-now').textContent = on && d.zAxisCompensation != null ? num(d.zAxisCompensation).toFixed(3) + ' mm' : '—';
    $('shutdown-now').textContent = on ? (d.autoShutdown === 'open' ? 'ligado: ' + num(d.autoShutdownTime) + ' min' : 'desligado') : '';
    setv($('rename'), d.name || '');

    // mapeamento
    setv($('map_mode'), c.map_mode); setv($('slot_mode'), c.slot_mode);
    ['leveling', 'flow_cali', 'timelapse'].forEach(function (k) { $('o-' + k).checked = !!c[k]; });
    [].forEach.call(document.querySelectorAll('#map select'), function (el) { setv(el, String(c.map_table[el.dataset.f] || 0)); });
    var j = S.last_job, txt = '';
    if (j && j.ok) txt = 'Último envio (' + j.when + '): ' + esc(j.file) + ' — ' +
      j.mapping.map(function (m) { return 'filamento ' + m.filament + ' → slot ' + m.slot; }).join(', ') +
      (j.changed ? ' (' + j.changed + ' linhas do G-code alteradas)' : ' (G-code sem alteração)') + (j.start ? '' : ' — só enviado');
    else if (j) txt = '<span style="color:var(--bad)">Último envio (' + j.when + ') falhou: ' + esc(j.error) + '</span>';
    $('lastjob').innerHTML = txt;

    $('agent').textContent = S.agent.live ? 'agente ativo' : 'agente inativo';
    $('agent').className = 'pill ' + (S.agent.live ? 'ok' : '');
    $('ver').textContent = 'Plugin Creator 5 v' + S.version + (S.threaded ? '' : ' · sem permissão de thread: leitura só com a aba aberta');
  }

  window.orca.onMessage(function (m) {
    if (!m) return;
    if (m.type === 'state') { S = m; render(); }
    else if (m.type === 'toast') toast(m.level, m.text);
    else if (m.type === 'thumb') { var t = $('thumb'); if (m.data) { t.src = 'data:image/png;base64,' + m.data; t.style.display = 'block'; } else toast('error', 'Sem prévia para esse arquivo.'); }
    else if (m.type === 'files') {
      $('files').innerHTML = m.list.length ? '<table>' + m.list.map(function (f) {
        return '<tr><td>' + esc(f) + '</td><td style="white-space:nowrap;text-align:right"><button data-thumb="' + esc(f) + '">Prévia</button> ' +
          '<button data-print="' + esc(f) + '">Imprimir</button></td></tr>'; }).join('') + '</table>' : 'Nenhum arquivo.';
    }
  });

  document.addEventListener('input', function (e) { if (e.target.dataset) e.target.dataset.dirty = '1'; });
  document.addEventListener('change', function (e) {
    var el = e.target, v = {};
    if (el.id === 'map_mode' || el.id === 'slot_mode') { v[el.id] = el.value; delete el.dataset.dirty; send('set', { values: v }); }
    else if (el.id && el.id.indexOf('o-') === 0) { v[el.id.slice(2)] = el.checked; send('set', { values: v }); }
    else if (el.dataset.f) {
      var table = {};
      [].forEach.call(document.querySelectorAll('#map select'), function (s) { delete s.dataset.dirty; if (s.value !== '0') table[s.dataset.f] = parseInt(s.value, 10); });
      send('set', { values: { map_table: table } });
    }
  });
  document.addEventListener('click', function (e) {
    var el = e.target, ds = el.dataset || {};
    var slot = el.closest ? el.closest('.slot') : null;
    if (el.id === 'b-conn') { send('connect', { ip: $('ip').value, serial: $('serial').value, code: $('code').value });
      $('code').value = ''; ['ip', 'serial', 'code'].forEach(function (k) { delete $(k).dataset.dirty; }); }
    else if (el.id === 'b-pause') cmd('job', 'pause');
    else if (el.id === 'b-resume') cmd('job', 'continue');
    else if (el.id === 'b-cancel') { if (confirm('Cancelar a impressão em andamento?')) cmd('job', 'cancel'); }
    else if (el.id === 'b-clear') cmd('clear', true);
    else if (el.id === 'b-light') cmd('light', !(S && S.detail && S.detail.lightStatus === 'open'));
    else if (el.id === 'b-files') send('files');
    else if (el.id === 'b-cam') {
      camOn = !camOn; cmd('camera', camOn); el.textContent = camOn ? 'Desligar câmera' : 'Ligar câmera';
      var img = $('cam'), d = (S && S.detail) || {};
      if (camOn) { setTimeout(function () { img.src = (d.cameraStreamUrl || ('http://' + S.cfg.ip + ':' + S.cam_port + '/?action=stream')); img.style.display = 'block'; }, 1200); }
      else { img.removeAttribute('src'); img.style.display = 'none'; }
    }
    else if (ds.thumb) send('thumb', { name: ds.thumb });
    else if (ds.print) { if (confirm('Imprimir ' + ds.print + ' agora?')) send('print', { name: ds.print }); }
    else if (ds.set) { var inp = $(ds.set); if (inp.value !== '') { cmd(ds.set, inp.value); delete inp.dataset.dirty; if (ds.set !== 'rename') inp.value = ''; } }
    else if (ds.z) { cmd('zoffset', (num(S && S.detail && S.detail.zAxisCompensation) + parseFloat(ds.z)).toFixed(3)); }
    else if (ds.t) {
      var n = parseInt(ds.t, 10), box = $('t' + n).querySelector('input'), val = ds.off ? 0 : box.value;
      if (val === '') return;
      if (n < 4) cmd('nozzle', val, { index: n }); else cmd(n === 4 ? 'bed' : 'chamber', val);
      box.value = ''; delete box.dataset.dirty;
    }
    else if (slot) {
      slotEdit = parseInt(slot.dataset.slot, 10);
      var cur = ((S.detail.matlStationInfo || {}).slotInfos || []).filter(function (x) { return x.slotId === slotEdit; })[0] || {};
      $('se-title').textContent = 'Slot ' + slotEdit; $('se-mat').value = cur.materialName || 'PLA';
      palSel = String(cur.materialColor || '').toUpperCase();
      [].forEach.call($('se-pal').children, function (p) { p.className = p.dataset.c === palSel ? 'sel' : ''; });
      $('sloted').className = '';
    }
    else if (ds.c) { palSel = ds.c; [].forEach.call($('se-pal').children, function (p) { p.className = p === el ? 'sel' : ''; }); }
    else if (el.id === 'se-no') $('sloted').className = 'hide';
    else if (el.id === 'se-ok') { cmd('slot', true, { slot: slotEdit, material: $('se-mat').value, color: palSel || '#FFFFFF' }); $('sloted').className = 'hide'; }
  });

  send('ready');
  setInterval(function () { if (document.visibilityState !== 'hidden') send('ping'); }, 6000);
})();
</script></body></html>
"""


# --------------------------------------------------------------------------- #
# Pacote
# --------------------------------------------------------------------------- #

@orca.plugin
class Creator5Plugin(orca.base):
    def register_capabilities(self):
        # Declara de uma vez o que o plugin usa, para o Orca perguntar uma única vez:
        # a impressora já configurada, a pasta temporária onde o Orca grava o
        # arquivo fatiado (o 3MF que o agente lê) e a thread de leitura.
        network, fs_read = [], []
        try:
            ip = HUB.settings()["ip"]
            if ip:
                network.append(f"http://{ip}")
        except Exception:
            HUB.cfg = None          # sem contexto de plugin ainda: lê na primeira mensagem
        fs_read.extend(job_temp_grants(os.environ))
        try:
            orca.request_permissions(fs_read=fs_read, network=network, threading=True)
        except TypeError:
            orca.request_permissions(fs_read=fs_read, threading=True)
        orca.register_capability(C5Page)
        orca.register_capability(C5Agent)

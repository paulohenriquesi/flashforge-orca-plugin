"""Stub minimo do modulo `orca` para testar o plugin fora do OrcaSlicer."""
import os, sys, types

REG = {"caps": [], "perms": None, "plugin": None}
STORAGE = os.environ["C5_STORAGE"]

class base:
    pass

def plugin(cls):
    REG["plugin"] = cls
    return cls

def register_capability(cls):
    REG["caps"].append(cls)

def request_permissions(**kw):
    REG["perms"] = kw
    return True

pages = types.ModuleType("orca.pages")
class PagesPluginCapabilityBase:
    def __init__(self):
        self.sent = []
    def post_message(self, data):
        self.sent.append(data)
pages.PagesPluginCapabilityBase = PagesPluginCapabilityBase

printer_agent = types.ModuleType("orca.printer_agent")
class PrinterAgentBase:
    def __init__(self):
        pass
class AgentInfo:
    def __init__(self, id, name, version, description):
        self.id, self.name, self.version, self.description = id, name, version, description
printer_agent.PrinterAgentBase = PrinterAgentBase
printer_agent.AgentInfo = AgentInfo

host = types.ModuleType("orca.host")
host.plugin = types.SimpleNamespace(storage=lambda: STORAGE)
sys.modules["orca.pages"] = pages
sys.modules["orca.printer_agent"] = printer_agent
sys.modules["orca.host"] = host

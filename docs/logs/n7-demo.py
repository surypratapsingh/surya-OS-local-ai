# N7 live demo. Run from novacore/: PYTHONPATH=src python3 ../docs/logs/n7-demo.py
import os, shutil, subprocess, tempfile, time
from pathlib import Path
from novacore.assistant import Assistant
from novacore.capabilities import CapabilityBroker
from novacore.companion import Companion
from novacore.config import ConversationConfig, DesktopConfig
from novacore.desktop import DesktopBridge, LinuxPlatform
from novacore.memory import MemoryStore

class NoModel:
    def complete(self, prompt):
        return "(chat model not installed in this demo)"

base = Path(tempfile.mkdtemp(prefix="n7demo-"))
temp = base / "tmp"; temp.mkdir()
for name, size, days in (("old-installer.part", 3_000_000, 4), ("crash.dmp", 1_200_000, 2), ("today.log", 500, 0)):
    p = temp / name; p.write_bytes(b"x" * size)
    t = time.time() - days * 86400; os.utime(p, (t, t))
program = base / "sleeper"; shutil.copy2(os.path.realpath(shutil.which("sleep")), program)
child = subprocess.Popen([str(program), "300"])
time.sleep(0.3)
config = DesktopConfig(apps={"sleeper": (str(program), "300")}, folders=(), confirm_all_actions=True,
                       pc_control=True, sites={"youtube": "https://www.youtube.com"})
bridge = DesktopBridge(config, LinuxPlatform(), memory=None, temp_root=temp)
memory = MemoryStore(base / "state" / "memories.jsonl")
assistant = Assistant(Companion(NoModel(), memory, ConversationConfig(6, 3)),
                      CapabilityBroker(base / "state" / "events.jsonl", bridge), None, bridge, confirm_all_actions=True)
for line in ["how is my pc doing", "yes", "set the volume to 40", "yes", "open youtube", "no",
             "close sleeper", "yes", "clean my temp files", "no", "clean my temp files", "yes"]:
    print(f"you> {line}")
    print(f"nova> {assistant.handle(line)}")
print("sleeper return code:", child.wait(timeout=5))
print("left in temp:", sorted(os.listdir(temp)))
shutil.rmtree(base)

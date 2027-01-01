"""K6-21: NovaCore obeys a spoken command, on Nucleus.

Starts the real NovaCore program with --voice and a configuration as an owner
writes it. The listener is TinyASR (novacore/voice/tinyasr-listen) and the
router NOVA's own command model (intent/model). The one thing that is not as it
will be: the sound comes from a file on the pendrive, because Nucleus has no
microphone driver yet. The same runs on Linux; tools/check-k6-voice.py compares.

usage: voice.py REPOSITORY
"""

import os
import re
import subprocess
import sys

ROOT = sys.argv[1]
CONFIG = f"""
[storage]
state_dir = "/tmp/nova"
[model]
command = ["/usr/bin/none"]
timeout_seconds = 600
max_output_chars = 2000
[router]
command = ["/usr/bin/python3", "-I", "{ROOT}/novacore/src/novacore/intent.py", "--model", "{ROOT}/intent/model/nova-intent.bin", "{{schema_file}}"]
use_stdin = true
timeout_seconds = 600
max_output_chars = 2000
[conversation]
history_turns = 4
memory_results = 2
[desktop]
confirm_all_actions = true
folders = ["/tmp"]
[voice]
listener = ["/usr/bin/tinyasr-listen", "/disk/tinyasr", "/disk/command.raw"]
confirm_seconds = 600
"""


def main() -> None:
    with open("/tmp/nova.toml", "w", encoding="utf-8") as f:
        f.write(CONFIG)
    done = subprocess.run([sys.executable, "-m", "novacore", "--config", "/tmp/nova.toml", "--voice"], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd="/tmp",
                          env={"PYTHONPATH": f"{ROOT}/novacore/src", "HOME": "/tmp", "LANG": "C.UTF-8", "PATH": "/usr/bin"})
    print("== NovaCore", f"exit={done.returncode}")
    # Names made from random numbers are different every time.
    print(re.sub(r"[0-9a-f]{32}", "<id>", done.stdout.decode("utf-8", "backslashreplace")))
    print("== the end")


main()

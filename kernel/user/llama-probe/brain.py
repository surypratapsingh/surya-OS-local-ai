"""K6-15: NovaCore with a language model of its own, on Nucleus.

Starts the real NovaCore program (python -m novacore) with a configuration as
an owner writes it, types at it, and prints what it answers. The chat model and
the router are llama.cpp's llama-completion with tools/gen-tiny-gguf.py's
model, whose weights are random: the chat answers are noise, and the router
picks some action, but only one that NovaCore's JSON schema allows. The same
runs on Linux, and tools/check-k6-llama.py compares the two.

usage: brain.py NOVACORE_SRC
"""

import os
import re
import subprocess
import sys
import time

RUNNER = '"/usr/bin/llama-completion", "-m", "/models/tiny.gguf", "-lm", "none", "-t", "1", "--temp", "0", "-lv", "0", "--no-display-prompt"'
CONFIG = f"""
[storage]
state_dir = "/tmp/nova"
[model]
command = [{RUNNER}, "-c", "8192", "-n", "24", "-f", "{{prompt_file}}"]
use_stdin = false
timeout_seconds = 600
max_output_chars = 2000
[router]
command = [{RUNNER}, "-c", "8192", "-n", "160", "-jf", "{{schema_file}}", "-f", "{{prompt_file}}"]
use_stdin = false
timeout_seconds = 600
max_output_chars = 2000
[conversation]
history_turns = 4
memory_results = 2
[desktop]
confirm_all_actions = true
folders = ["/tmp"]
"""
TYPED = """please do something for me
yes
/quit
"""


def main() -> None:
    pages, free = os.sysconf("SC_PHYS_PAGES"), os.sysconf("SC_AVPHYS_PAGES")
    print("memory:", "ok" if 0 < free < pages and 1 << 28 < pages * 4096 < 1 << 44 else (pages, free))
    print("time passes:", time.monotonic() > 0)
    with open("/tmp/nova.toml", "w", encoding="utf-8") as f:
        f.write(CONFIG)
    done = subprocess.run([sys.executable, "-m", "novacore", "--config", "/tmp/nova.toml"], input=TYPED.encode(),
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd="/tmp",
                          env={"PYTHONPATH": sys.argv[1], "HOME": "/tmp", "LANG": "C.UTF-8", "PATH": "/usr/bin"})
    text = done.stdout.decode("utf-8", "backslashreplace")
    print("== NovaCore", f"exit={done.returncode}")
    # Names made from random numbers are different every time.
    print(re.sub(r"[0-9a-f]{32}", "<id>", text))
    print("== files left:", sorted(os.listdir("/tmp/nova")))
    print("== the end")


main()

#!/usr/bin/env python3
"""Put llama.cpp, its test model and NovaCore on a Nucleus image (K6-15).

Writes into <build/k6> TINY.GUF (tools/gen-tiny-gguf.py), SCHEMA.TXT, TREE.BIN
and FILES.TXT (tools/gen-k6-novacore.py) and RUNS.TXT, what the image runs.

Usage: gen-k6-llama.py <build/k6>
"""

import importlib.util
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent


def load(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Two kinds of answer, one with a list of words, a number and a text.
SCHEMA = {"oneOf": [
    {"type": "object", "properties": {"say": {"type": "string", "minLength": 1, "maxLength": 20}},
     "required": ["say"], "additionalProperties": False},
    {"type": "object", "properties": {"color": {"enum": ["red", "green"]}, "count": {"type": "integer", "minimum": 1, "maximum": 99}},
     "required": ["color", "count"], "additionalProperties": False},
]}
# `-lm none`: Nucleus does not map files into memory. `-lv 1`: errors only.
LLAMA = ["/usr/bin/llama-completion", "-lm", "none", "-lv", "1", "-c", "512", "-m"]
MODEL = "/models/tiny.gguf"
GREEDY = ["--temp", "0"]
RUNS = {
    # Always the likeliest token, on one thread and on two.
    "llama-greedy": [*LLAMA, MODEL, *GREEDY, "-t", "1", "-n", "200", "-p", "open the timer"],
    "llama-threads": [*LLAMA, MODEL, *GREEDY, "-t", "2", "-n", "8", "-p", "open the timer"],
    # Tokens drawn at random, from a seed that is given.
    "llama-drawn": [*LLAMA, MODEL, "--temp", "1.5", "-s", "7", "-t", "1", "-n", "200", "-p", "what time is it"],
    # The same from /dev/urandom: the text differs every time.
    **{f"llama-urandom-{n}": [*LLAMA, MODEL, "--temp", "1.5", "-t", "1", "-n", "40", "-p", "what time is it"] for n in (1, 2)},
    # Tokens only where a JSON schema allows them.
    **{f"llama-schema-{seed}": [*LLAMA, MODEL, "--temp", "1", "-s", str(seed), "-t", "1", "-n", "200", "-jf", "/schema.json",
                                "--no-display-prompt", "-p", "answer"] for seed in range(1, 7)},
    # What cannot work says so.
    "llama-no-model": [*LLAMA, "/models/none.gguf", "-p", "x"],
    "llama-not-a-model": [*LLAMA, "/brain.py", "-p", "x"],
    # NovaCore, which starts llama.cpp itself.
    "brain": ["/usr/bin/python3", "/brain.py", f"{ROOT}/novacore/src"],
}


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    out = Path(sys.argv[1])
    (out / "TINY.GUF").write_bytes(load("gen-tiny-gguf").model())
    (out / "SCHEMA.TXT").write_text(json.dumps(SCHEMA), encoding="utf-8")
    load("gen-k6-novacore").put_tree(out, ROOT / "kernel/user/llama-probe/brain.py", "/brain.py", [
        "/usr/bin/llama-completion\tLLAMA.ELF\n", f"{MODEL}\tTINY.GUF\n", "/schema.json\tSCHEMA.TXT\n"])
    lines = ["\t".join([label, "PYTHON.ELF" if label == "brain" else "LLAMA.ELF", *argv]) + "\n" for label, argv in RUNS.items()]
    (out / "RUNS.TXT").write_text("".join(lines), encoding="utf-8", newline="\n")
    print(f"gen-k6-llama: {len(RUNS)} runs, a model of {(out / 'TINY.GUF').stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())

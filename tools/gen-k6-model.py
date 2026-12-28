#!/usr/bin/env python3
"""Put what the real-model image runs into <build/k6> (K6-19): SCHEMA.TXT,
FILES.TXT and RUNS1.TXT, RUNS2.TXT, one list for each of two machines.

Usage: gen-k6-model.py <build/k6>
"""

import json
from pathlib import Path
import sys

MODEL = "/disk/MODEL.GGUF"
# `-lm none`: Nucleus does not map files into memory. `-lv 1`: errors only.
LLAMA = ["-m", MODEL, "-lm", "none", "-lv", "1", "-c", "512", "-t", "1", "--temp", "0"]
SCHEMA = {"type": "object", "properties": {"city": {"type": "string", "maxLength": 20}, "country": {"enum": ["France", "Japan", "India"]}},
          "required": ["city", "country"], "additionalProperties": False}
TEXT = ["-no-cnv", "-n", "24", "-p", "The capital of France is"]
# Name of the run: program, arguments. LLAMA.ELF uses SSE2 only, LLAMAVX.ELF AVX2.
LISTS = [
    {"model-text": ("LLAMA.ELF", TEXT), "model-text-avx": ("LLAMAVX.ELF", TEXT)},
    {
        # As a chat, in the form the model was trained on (its own template).
        "model-chat": ("LLAMAVX.ELF", ["-cnv", "-st", "-n", "16", "--no-display-prompt", "-p", "What is the capital of France?"]),
        "model-json": ("LLAMAVX.ELF", ["-no-cnv", "-n", "40", "--no-display-prompt", "-jf", "/schema.json", "-p", "The capital of Japan, as JSON:"]),
    },
]


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    out = Path(sys.argv[1])
    (out / "SCHEMA.TXT").write_text(json.dumps(SCHEMA), encoding="utf-8")
    (out / "FILES.TXT").write_text("/\n/schema.json\tSCHEMA.TXT\n", encoding="utf-8", newline="\n")
    for number, runs in enumerate(LISTS, start=1):
        lines = ["\t".join([label, program, "/usr/bin/llama-completion", *LLAMA, *argv]) + "\n" for label, (program, argv) in runs.items()]
        (out / f"RUNS{number}.TXT").write_text("".join(lines), encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

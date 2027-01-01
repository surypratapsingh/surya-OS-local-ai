#!/usr/bin/env python3
"""Put what the voice image runs into <build/k6>, and its sound into <sounds> (K6-21).

<sounds>/speech.raw   a person: 11 s of President Kennedy's speech of 1961, from
                      the WAV file given
<sounds>/command.raw  espeak-ng: a command to NOVA, a sentence that is not for
                      NOVA, and "yes", with silence between them
Both are 16 kHz mono s16le, without a header. In <build/k6>: TREE.BIN and
FILES.TXT (tools/gen-k6-novacore.py) and RUNS1.TXT, RUNS2.TXT, one list for each of
two machines.

Usage: gen-k6-voice.py <build/k6> <sounds> <speech.wav>     (needs espeak-ng)
"""

import array
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import wave

ROOT = Path(__file__).resolve().parent.parent
RATE = 16000
# Words that TinyASR hears right from this synthetic voice. It does not always:
# docs/logs/k6-21-voice.log has the phrases it misheard.
SAID = ("Nova, please set a timer for five minutes.", "I am going to the market now.", "yes.")
LISTEN = ["/usr/bin/tinyasr-listen", "/disk/tinyasr"]
# Name of the run: program, arguments.
LISTS = [
    {
        "voice-person": ("TINYASR.ELF", [*LISTEN, "/disk/speech.raw"]),
        # What cannot work says so.
        "voice-no-model": ("TINYASR.ELF", [LISTEN[0], "/none", "/disk/speech.raw"]),
        "voice-no-sound": ("TINYASR.ELF", [*LISTEN, "/disk/none.raw"]),
    },
    {"voice-novacore": ("PYTHON.ELF", ["/usr/bin/python3", "/voice.py", str(ROOT)])},
]


def load(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def samples(wav: bytes) -> array.array:
    """A mono 16-bit WAV file at RATE, by straight lines between its samples."""
    with wave.open(io.BytesIO(wav)) as f:
        if (f.getnchannels(), f.getsampwidth()) != (1, 2):
            raise SystemExit("gen-k6-voice: not a mono 16-bit WAV file")
        rate, data = f.getframerate(), array.array("h", f.readframes(f.getnframes()))
    if sys.byteorder == "big":
        data.byteswap()
    out = array.array("h")
    for i in range((len(data) - 1) * RATE // rate):
        at, part = divmod(i * rate, RATE)
        out.append((data[at] * (RATE - part) + data[at + 1] * part) // RATE)
    return out


def write(path: Path, data: array.array) -> None:
    if sys.byteorder == "big":
        data.byteswap()
    path.write_bytes(data.tobytes())


def main() -> int:
    if len(sys.argv) != 4:
        print(__doc__)
        return 2
    out, sounds, speech = map(Path, sys.argv[1:])
    write(sounds / "speech.raw", samples(speech.read_bytes()))
    command = array.array("h", [0] * (RATE // 2))
    for sentence in SAID:
        # A file, not --stdout: a WAV file on a pipe does not know its length.
        said = sounds / "said.wav"
        subprocess.run(["espeak-ng", "-v", "en-us", "-s", "130", "-w", str(said), sentence], check=True)
        command += samples(said.read_bytes()) + array.array("h", [0] * (2 * RATE))
        said.unlink()
    write(sounds / "command.raw", command)
    load("gen-k6-novacore").put_tree(out, ROOT / "kernel/user/voice-probe/voice.py", "/voice.py", ["/usr/bin/tinyasr-listen\tTINYASR.ELF\n"])
    for number, runs in enumerate(LISTS, start=1):
        lines = ["\t".join([label, program, *argv]) + "\n" for label, (program, argv) in runs.items()]
        (out / f"RUNS{number}.TXT").write_text("".join(lines), encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

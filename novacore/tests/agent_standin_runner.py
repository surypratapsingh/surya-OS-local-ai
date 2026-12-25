"""A stand-in for `ollama run <model> --format json`, for N8b's tests.

It reads the agent prompt on stdin, as a real runner does, and prints one JSON
step. It decides from the prompt alone: the owner's goal and what NOVA OS
answered so far. It never works out a sum itself, so a note that holds the
right answer proves the loop passed NOVA OS's answer back to the model.

Goals it understands: "work out|calculate <sum>" with an optional "and keep
it as a note". Anything else is chat.
"""

from __future__ import annotations

import json
import re
import sys

SPOKEN = (("divided by", "/"), ("times", "*"), ("plus", "+"), ("minus", "-"))


def step(prompt: str) -> dict[str, object]:
    goal_at = prompt.rfind("Owner's goal: ")
    goal_line, _, history = prompt[goal_at + len("Owner's goal: "):].partition("\n")
    goal = goal_line.strip().lower()
    answers = re.findall(r"^(NOVA OS answered|Problem): (.*)$", history, re.M)
    found = re.search(r"(?:work out|calculate)\s+(.+?)(?:\s+and\s+keep.*)?$", goal)
    if not found:
        return {"thought": "This is not about NOVA OS.", "chat": True}
    expression = found.group(1)
    for words, sign in SPOKEN:
        expression = expression.replace(words, sign)
    expression = re.sub(r"\s+", "", expression)
    wants_note = "note" in goal
    if not answers:
        return {"thought": f"Work out {expression} on the calculator.", "action": "nova_os.calc", "args": {"expression": expression}}
    kind, last = answers[-1]
    if kind == "Problem":
        return {"thought": "NOVA OS reported a problem.", "answer": f"NOVA OS could not do it: {last}"}
    total = re.search(r" = (-?\d+) ", last)
    if total and wants_note and not any("Added the note" in text for _, text in answers):
        return {
            "thought": f"It is {total.group(1)}. Now keep it as a note.",
            "action": "nova_os.note_add",
            "args": {"text": f"{expression} = {total.group(1)}"},
        }
    result = next((re.search(r" = (-?\d+) ", text) for _, text in answers if re.search(r" = (-?\d+) ", text)), None)
    if result is None:
        return {"thought": "NOVA OS gave no number.", "answer": f"NOVA OS said: {last}"}
    saved = " I saved it as a note." if wants_note else ""
    return {"thought": "Done.", "answer": f"{expression} is {result.group(1)}.{saved}"}


if __name__ == "__main__":
    print(json.dumps(step(sys.stdin.read())))

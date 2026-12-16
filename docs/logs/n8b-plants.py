"""N8b plants: each mutation must make tests.test_agent fail. Usage: python3 n8b-plants.py REPO"""
import subprocess, sys, pathlib
ROOT = pathlib.Path(sys.argv[1])
NC = ROOT / "novacore"
PLANTS = [
 ("src/novacore/agent.py", 'if not isinstance(name, str) or name not in actions:', 'if not isinstance(name, str):', "unknown action accepted"),
 ("src/novacore/agent.py", 'result = self.broker.request(name, dict(args))', 'result = self.broker.request(name, dict(args), owner_confirmed=True)', "model skips the owner's yes"),
 ("src/novacore/agent.py", 'lines.append(("NOVA OS answered: " if step.ok else "Problem: ") + step.observation)', 'pass', "answers never reach the model"),
 ("src/novacore/agent.py", '>= MAX_REPEATS - 1:', '>= 99:', "repeats not stopped"),
 ("src/novacore/agent.py", 'if bad_replies >= MAX_BAD_REPLIES:', 'if bad_replies >= 99:', "bad replies never give up"),
 ("src/novacore/agent.py", 'if action.name.startswith("nova_os.")', 'if action.name', "other actions offered"),
 ("src/novacore/agent.py", 'f"Owner\'s goal: {owner_words(goal)}"', 'f"Owner\'s goal: {goal}"', "goal can add prompt lines"),
 ("src/novacore/assistant.py", 'return self._agent_reply(pending.text, resumed)', 'return format_result(result)', "agent stops after the yes"),
 ("src/novacore/agent.py", 'raise BadReply("text follows the JSON object")', 'pass', "trailing text accepted"),
]
def run():
    return subprocess.run([sys.executable, "-m", "unittest", "tests.test_agent"], cwd=NC, env={"PYTHONPATH": "src:tests", "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=600)
base = run()
print("baseline:", base.stderr.strip().splitlines()[-1])
assert base.returncode == 0, base.stderr[-2000:]
caught = 0
for rel, old, new, why in PLANTS:
    path = NC / rel
    text = path.read_text()
    assert text.count(old) == 1, (rel, why)
    path.write_text(text.replace(old, new))
    try:
        ok = run().returncode != 0
    finally:
        path.write_text(text)
    caught += ok
    print(("CAUGHT " if ok else "MISSED ") + why)
print(f"{caught} of {len(PLANTS)} caught")
